import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from core.reference_monitor import (
    DEFAULT_TARGETS,
    REFERENCE_CHECK_INTERVAL_SECONDS,
    REFERENCE_RETRY_SECONDS,
    ReferenceCheckReport,
    ReferenceCheckResult,
    ReferenceMonitor,
    ReferenceSnapshot,
    ReferenceTarget,
    _NoRedirect,
    append_reference_history,
    load_reference_snapshots,
    read_reference_history,
    retry_delay_for_report,
    save_reference_snapshots,
    seconds_until_next_check,
)


class Response:
    def __init__(self, payload, status=200, headers=None):
        self.status = status
        self.headers = headers or {}
        self.payload = payload if isinstance(payload, bytes) else json.dumps(payload).encode('utf-8')

    def read(self, limit):
        return self.payload[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class Opener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request.full_url, dict(request.header_items()), timeout))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class ReferenceMonitorTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.commit = ReferenceTarget('commit', 'owner', 'repo', label='Commit source')
        self.release = ReferenceTarget('release', 'owner', 'repo', 'release', label='Release source')
        self.sha = 'a' * 40

    def test_default_targets_are_fixed_github_api_sources(self):
        self.assertIn('DamonBBQ/shushu-s-harmonica', {target.repository for target in DEFAULT_TARGETS})
        for target in DEFAULT_TARGETS:
            with self.subTest(target=target.key):
                self.assertTrue(target.api_url.startswith('https://api.github.com/repos/'))
                self.assertNotIn('raw.githubusercontent.com', target.api_url)
                self.assertNotIn('github.com/login', target.api_url)

    def test_initial_unchanged_and_changed_results(self):
        responses = [
            Response([{'sha': self.sha}]), Response({'tag_name': 'v1.3.0'}),
            Response([{'sha': self.sha}]), Response({'tag_name': 'v1.3.0'}),
            Response([{'sha': 'b' * 40}]), Response({'tag_name': 'v1.4.0'}),
        ]
        monitor = ReferenceMonitor((self.commit, self.release), opener=Opener(responses), sleep=lambda _: None)
        first = monitor.check(now=1)
        second = monitor.check({item.target_key: ReferenceSnapshot(
            item.target_key, item.identifier, item.etag, item.checked_at,
        ) for item in first.results}, now=2)
        previous = {item.target_key: ReferenceSnapshot(
            item.target_key, item.identifier, item.etag, item.checked_at,
        ) for item in second.results}
        third = monitor.check(previous, now=3)

        self.assertEqual([item.status for item in first.results], ['initial', 'initial'])
        self.assertEqual([item.status for item in second.results], ['unchanged', 'unchanged'])
        self.assertEqual([item.status for item in third.results], ['changed', 'changed'])
        self.assertEqual(third.changed_count, 2)
        self.assertEqual(third.results[0].previous_identifier, self.sha)

    def test_etag_is_sent_and_304_preserves_identifier(self):
        error = HTTPError(self.commit.api_url, 304, 'Not Modified', {}, None)
        opener = Opener([error])
        monitor = ReferenceMonitor((self.commit,), opener=opener, sleep=lambda _: None)
        previous = {'commit': ReferenceSnapshot('commit', self.sha, '"etag"', 'old')}

        report = monitor.check(previous)

        self.assertEqual(report.results[0].status, 'unchanged')
        self.assertEqual(report.results[0].identifier, self.sha)
        self.assertEqual(opener.calls[0][1].get('If-none-match'), '"etag"')

    def test_redirect_handler_rejects_redirects(self):
        handler = _NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, 'Found', {}, 'https://example.com'))

    def test_rate_limit_is_not_retried_and_sets_retry_delay(self):
        error = HTTPError(self.commit.api_url, 429, 'Too Many Requests', {'Retry-After': '120'}, None)
        opener = Opener([error])
        monitor = ReferenceMonitor((self.commit,), opener=opener, sleep=lambda _: None)

        report = monitor.check()

        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(report.results[0].status, 'error')
        self.assertEqual(report.results[0].retry_after, 120)
        self.assertEqual(retry_delay_for_report(report), REFERENCE_RETRY_SECONDS)

    def test_network_error_is_retried_then_can_succeed(self):
        opener = Opener([URLError('offline'), Response([{'sha': self.sha}])])
        sleeps = []
        monitor = ReferenceMonitor(
            (self.commit,), opener=opener, sleep=sleeps.append,
        )

        report = monitor.check()

        self.assertEqual(report.results[0].status, 'initial')
        self.assertEqual(len(opener.calls), 2)
        self.assertEqual(sleeps, [1.0])

    def test_persistent_network_error_is_recorded(self):
        opener = Opener([URLError('offline'), URLError('offline')])
        monitor = ReferenceMonitor((self.commit,), opener=opener, sleep=lambda _: None)

        report = monitor.check()

        self.assertEqual(report.results[0].status, 'error')
        self.assertIn('无法连接 GitHub', report.results[0].error)
        self.assertEqual(retry_delay_for_report(report), REFERENCE_RETRY_SECONDS)

    def test_partial_failure_retries_instead_of_waiting_six_hours(self):
        opener = Opener([Response([{'sha': self.sha}]), URLError('offline'), URLError('offline')])
        monitor = ReferenceMonitor((self.commit, self.release), opener=opener, sleep=lambda _: None)

        report = monitor.check()

        self.assertEqual([item.status for item in report.results], ['initial', 'error'])
        self.assertEqual(retry_delay_for_report(report), REFERENCE_RETRY_SECONDS)

    def test_oversized_and_invalid_responses_are_rejected(self):
        oversized = ReferenceMonitor(
            (self.commit,), opener=Opener([Response(b'x' * 20)]), max_bytes=10,
        )
        invalid = ReferenceMonitor(
            (self.commit,), opener=Opener([Response(b'{broken')]), sleep=lambda _: None,
        )
        self.assertEqual(oversized.check().results[0].status, 'error')
        self.assertEqual(invalid.check().results[0].status, 'error')

    def test_stop_event_cancels_remaining_targets_without_network_calls(self):
        opener = Opener([])
        stop = Event()
        stop.set()
        monitor = ReferenceMonitor((self.commit, self.release), opener=opener)

        report = monitor.check(stop_event=stop)

        self.assertEqual(opener.calls, [])
        self.assertEqual([item.status for item in report.results], ['cancelled', 'cancelled'])

    def test_state_and_history_roundtrip_and_rotate(self):
        state_path = self.directory / 'state.json'
        history_path = self.directory / 'history.jsonl'
        snapshot = ReferenceSnapshot('commit', self.sha, '"etag"', '2026-11-29T00:00:00+00:00')
        save_reference_snapshots(state_path, {'commit': snapshot})
        self.assertEqual(load_reference_snapshots(state_path), {'commit': snapshot})

        result = ReferenceCheckResult(
            'commit', 'owner/repo', 'Commit source', 'changed', 'b' * 40, self.sha,
            '2026-11-29T00:00:00+00:00', url='https://github.com/owner/repo',
        )
        report = ReferenceCheckReport('2026-11-29T00:00:00+00:00', 'manual', (result,))
        with patch('core.reference_monitor._MAX_HISTORY_BYTES', 200):
            append_reference_history(history_path, report)
            append_reference_history(history_path, report)
            append_reference_history(history_path, report)
        self.assertTrue(history_path.with_name(history_path.name + '.1').exists())
        lines = read_reference_history(history_path)
        self.assertTrue(lines)
        self.assertIn('Commit source', lines[-1])
        self.assertIn('→', lines[-1])

    def test_corrupt_state_is_ignored(self):
        path = self.directory / 'state.json'
        path.write_text('{broken', encoding='utf-8')
        self.assertEqual(load_reference_snapshots(path), {})

    def test_next_check_delay_uses_six_hour_interval(self):
        self.assertEqual(seconds_until_next_check(None, now=100), 0)
        self.assertEqual(seconds_until_next_check(100, now=100), REFERENCE_CHECK_INTERVAL_SECONDS)
        self.assertEqual(seconds_until_next_check(100, now=100 + REFERENCE_CHECK_INTERVAL_SECONDS), 0)


if __name__ == '__main__':
    unittest.main()
