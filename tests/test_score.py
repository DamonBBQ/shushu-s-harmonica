import json
import os
import unittest
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import mido

from core.mapping import build_play_notes, to_action
from core.midi_preprocess import MidiPreprocessOptions
from core.score import (
    ScoreEvent,
    assign_score_artists,
    load_midi,
    load_score,
    load_txt,
    score_artist_candidates,
)
from core.updater import RemoteScore, ScoreUpdater, UpdateCheck, UpdateError, _read_url, git_blob_sha
from tools.copy_bundled_scores import copy_bundled_scores


class ScoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def load_text(self, text):
        path = self.directory / 'example.txt'
        path.write_text(text, encoding='utf-8-sig')
        return load_txt(path)

    def load_midi_file(self, midi):
        path = self.directory / 'example.mid'
        midi.save(path)
        return load_midi(path)

    def test_bundled_scores(self):
        root = Path(__file__).resolve().parents[1]
        fixture = Path(__file__).resolve().parent / 'fixtures' / 'sample.mid'
        for path, count in ((fixture, 42), (root / 'scores' / '富士山下.txt', 431)):
            with self.subTest(name=path.name):
                score = load_score(path)
                self.assertEqual(len(score.events), count)
                self.assertEqual(len(build_play_notes(score.events)[0]), count)

    def test_basic_txt_retains_rests_and_extensions(self):
        score = self.load_text('TITLE=测试\nBPM=120\n0 | ^#1-- - // 延长\n i | 0--\n')
        self.assertEqual(score.name, '测试')
        self.assertEqual(
            [(event.pitch, event.start, event.duration) for event in score.events],
            [(73, 0.5, 2.0), (72, 2.5, 0.5)],
        )
        self.assertEqual(score.length, 4.5)

    def test_txt_grid_subdivides_notes_rests_and_extensions(self):
        score = self.load_text('BPM=120\nGRID=4\n5- - | 0 - ^1--- 0\n')
        self.assertEqual(
            [(event.pitch, event.start, event.duration) for event in score.events],
            [(67, 0.0, 0.375), (72, 0.625, 0.5)],
        )
        self.assertEqual(score.length, 1.25)

    def test_txt_accepts_fullwidth_notation_without_rewriting_title(self):
        score = self.load_text(
            'ＴＩＴＬＥ＝Ａ乐章＝１\nＢＰＭ＝１２０．０\nＧＲＩＤ＝４\n'
            '０－｜ｂ５− ＾♯１－－－ ／／ 包含升半音\n＃４ ｜ ｉ'
        )
        other = self.load_text('BPM=120\nGRID=4\n0- | b5- ^#1--- #4 | i')
        self.assertEqual(score.name, 'Ａ乐章＝１')
        self.assertEqual(score.events, other.events)
        self.assertEqual(score.length, other.length)

    def test_txt_snapshot_rejects_replacement_after_hashing(self):
        path = self.directory / 'example.txt'
        first = self.load_text('1 2 3')
        self.assertTrue(first.source_sha256)
        self.assertEqual(load_score(path, source_sha256=first.source_sha256), first)
        path.write_text('3 2 1', encoding='utf-8-sig')
        with self.assertRaisesRegex(ValueError, '文件已变化'):
            load_score(path, source_sha256=first.source_sha256)
        path.write_bytes(b'\xff\xff')
        with self.assertRaisesRegex(ValueError, '另存为 UTF-8'):
            load_score(path)

    def test_invalid_txt_reports_line_and_token(self):
        cases = (
            ('BPM=120\n1 9 2', r'第 2 行.*9'),
            ('BPM=120\n1 ９ 2', r'第 2 行.*９'),
            ('BPM=120\n1 ① 2', r'第 2 行.*①'),
            ('BPM=120\n1 mistake 2', r'第 2 行.*mistake'),
            ('1\nBPM=inf', r'第 2 行.*BPM'),
            ('1\nBPM=nan', r'第 2 行.*BPM'),
            ('1\nGRID=2.5', r'第 2 行.*GRID'),
            ('\n@format example/1\n1', r'第 2 行.*@format'),
            ('示例 — 三角洲口琴谱\n键位标记 + - #\n1', r'第 2 行.*键位文本谱'),
        )
        for text, match in cases:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, match):
                self.load_text(text)

    def test_midi_pairs_by_track_and_shares_tempo_with_note_tracks(self):
        midi = mido.MidiFile(type=1, ticks_per_beat=1000)
        tempo = midi.add_track()
        melody = midi.add_track()
        second = midi.add_track()
        tempo.append(mido.MetaMessage('set_tempo', tempo=1_000_000, time=200))
        tempo.append(mido.MetaMessage('end_of_track', time=400))
        melody.append(mido.Message('note_on', channel=0, note=60, time=0))
        melody.append(mido.Message('note_off', channel=0, note=60, time=240))
        second.append(mido.Message('note_on', channel=0, note=60, time=160))
        second.append(mido.Message('note_on', channel=0, note=60, velocity=0, time=320))

        path = self.directory / 'example.mid'
        midi.save(path)
        score = load_midi(path, options=MidiPreprocessOptions(mode='legacy'))
        self.assertEqual(len(score.events), 2)
        self.assertAlmostEqual(score.events[0].duration, 0.14)
        self.assertAlmostEqual(score.events[1].start, 0.08)
        self.assertAlmostEqual(score.events[1].duration, 0.30)
        self.assertAlmostEqual(score.length, 0.5)
        notes, _, dropped = build_play_notes(score.events)
        self.assertEqual(dropped, 0)
        self.assertAlmostEqual(notes[0].duration, 0.08)
        self.assertAlmostEqual(notes[1].duration, 0.30)

    def test_chooses_next_chord_pitch_when_highest_note_is_too_short(self):
        midi = mido.MidiFile(ticks_per_beat=1000)
        track = midi.add_track()
        track.extend((
            mido.Message('note_on', note=60, time=0),
            mido.Message('note_on', note=72, time=0),
            mido.Message('note_off', note=72, time=100),
            mido.Message('note_off', note=60, time=500),
        ))
        path = self.directory / 'example.mid'
        midi.save(path)
        score = load_midi(path, options=MidiPreprocessOptions(mode='legacy'))
        for speed, pitch in ((1.0, 60), (0.5, 72)):
            with self.subTest(speed=speed):
                notes, _, dropped = build_play_notes(score.events, speed=speed)
                self.assertEqual(dropped, 0)
                self.assertEqual(len(notes), 1)
                note = notes[0]
                self.assertEqual((note.key_index, note.shift, note.sharp), to_action(pitch))


class ScoreArtistTests(unittest.TestCase):
    def test_common_filename_formats_group_the_same_artist(self):
        names = (
            '【FF14】七里香 - 周杰伦.mid',
            '周杰伦 枫 单轨调.mid',
            '安静{周杰伦}.mid',
            '搁浅-周杰伦.mid',
            '花海--周杰伦.mid',
            '晴天 - 周杰伦.mid',
        )
        self.assertEqual(assign_score_artists(names), {name: '周杰伦' for name in names})

    def test_artist_needs_at_least_three_scores(self):
        names = ('七里香 - 周杰伦.mid', '晴天 - 周杰伦.mid', '遇见 - 孙燕姿.mid')
        self.assertEqual(assign_score_artists(names), {})

    def test_prefix_suffix_and_braced_names_group_existing_artist(self):
        names = (
            '【FF14】我怀念的 - 孙燕姿.mid',
            '孙燕姿 绿光 单轨 适合调教.mid',
            '孙燕姿-逆光.mid',
            '第一天 孙燕姿.mid',
            '遇见-孙燕姿.mid',
        )
        self.assertEqual(assign_score_artists(names), {name: '孙燕姿' for name in names})

    def test_generic_library_labels_do_not_become_artists(self):
        names = (
            '三角洲口琴-后来（片段）.mid',
            '三角洲适配-父亲.mid',
            '三角洲行动守夜人口琴-光辉岁月(片段).mid',
        )
        self.assertEqual(assign_score_artists(names), {})

    def test_collaboration_and_version_suffix_are_cleaned(self):
        candidates = score_artist_candidates(
            '打上花火 - DAOKO×米津玄师（三角洲口琴适配版）.mid'
        )
        self.assertIn('DAOKO×米津玄师', candidates)
        self.assertNotIn('DAOKO×米津玄师（三角洲口琴适配版）', candidates)


class PlaybackPlanTests(unittest.TestCase):
    def test_speed_uses_wall_time_and_keeps_source_timestamps(self):
        quick = [ScoreEvent(60, 0, 0.08), ScoreEvent(62, 0.08, 0.08)]
        self.assertEqual(build_play_notes(quick, speed=2), ([], 0, 2))

        short = [ScoreEvent(60, 0, 0.06), ScoreEvent(62, 0.06, 0.06)]
        notes, _, dropped = build_play_notes(short, speed=0.5)
        self.assertEqual(dropped, 0)
        self.assertEqual([(note.start, note.duration) for note in notes], [(0, 0.06), (0.06, 0.06)])

    def test_overlapping_note_must_fit_before_next_onset(self):
        events = [ScoreEvent(60, 0, 0.5), ScoreEvent(62, 0.05, 0.3)]
        notes, _, dropped = build_play_notes(events)
        self.assertEqual(dropped, 1)
        self.assertEqual([note.start for note in notes], [0.05])

        notes, _, dropped = build_play_notes(events, speed=0.5)
        self.assertEqual(dropped, 0)
        self.assertAlmostEqual(notes[0].duration, 0.05)

    def test_exact_duration_boundary_survives_float_rounding(self):
        events = [ScoreEvent(60, 10.0, 0.072), ScoreEvent(62, 10.072, 0.5)]
        notes, _, dropped = build_play_notes(events)
        self.assertEqual(dropped, 0)
        self.assertEqual(len(notes), 2)

    def test_short_note_is_extended_for_fast_playback_when_space_remains(self):
        events = [ScoreEvent(60, 0, 0.06), ScoreEvent(62, 0.2, 0.2)]
        notes, _, dropped = build_play_notes(events, speed=2)
        self.assertEqual(dropped, 0)
        self.assertAlmostEqual(notes[0].duration, 0.104)
        self.assertAlmostEqual(notes[1].duration, 0.2)

    def test_minimum_attack_can_use_the_tail_gap_as_margin(self):
        notes, _, dropped = build_play_notes([ScoreEvent(60, 0, 0.06)])
        self.assertEqual(dropped, 0)
        self.assertEqual(len(notes), 1)
        self.assertAlmostEqual(notes[0].duration, 0.06)

    def test_short_note_without_space_is_still_dropped(self):
        events = [ScoreEvent(60, 0, 0.06), ScoreEvent(62, 0.08, 0.08)]
        notes, _, dropped = build_play_notes(events, speed=2)
        self.assertEqual(notes, [])
        self.assertEqual(dropped, 2)

    def test_auto_fit_accounts_for_manual_offset(self):
        events = [ScoreEvent(48, 0, 0.5), ScoreEvent(85, 0.5, 0.5)]
        _, corrected, _ = build_play_notes(events, transpose=12)
        _, manual_only, _ = build_play_notes(events, transpose=12, auto_fit=False)
        self.assertEqual(corrected, 0)
        self.assertEqual(manual_only, 12)


class Response:
    def __init__(self, data, headers=None):
        self.data = data
        self.headers = headers or {}
        self.stream = BytesIO(data)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, size=-1):
        return self.stream.read(size)


class ScoreUpdaterTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.scores_dir = Path(directory.name)
        self.updater = ScoreUpdater(self.scores_dir)

    @staticmethod
    def remote(name: str, data: bytes) -> RemoteScore:
        return RemoteScore(name=name, blob_sha=git_blob_sha(data), size=len(data))

    def write_manifest(self, names):
        path = self.scores_dir / '.git-scores.json'
        path.write_text(json.dumps({'version': 1, 'scores': list(names)}), encoding='utf-8')

    def test_bundled_git_manifest_lists_existing_score_files(self):
        scores = Path(__file__).resolve().parents[1] / 'scores'
        manifest = json.loads((scores / '.git-scores.json').read_text(encoding='utf-8'))
        managed = ScoreUpdater(scores).bundled_score_names()
        self.assertEqual(len(manifest['scores']), len(managed))

    def test_reimported_local_score_is_excluded_from_future_updates(self):
        self.write_manifest(['被删.txt', 'keep.txt'])
        local = self.scores_dir / '被删.TXT'
        local.write_bytes(b'TITLE=local\n1 2 3\n')
        self.updater.mark_local(local.name)
        remote = (self.remote(local.name, b'TITLE=remote\n1 2\n'),)
        with patch('core.updater._fetch_remote_scores', return_value=remote):
            check = self.updater.check_for_updates()
        self.assertEqual(self.updater.managed_score_names(), {'keep.txt'})
        self.assertEqual(check.local_conflicts, (local.name,))
        self.assertFalse(check.updates)
        self.assertEqual(local.read_bytes(), b'TITLE=local\n1 2 3\n')

    def test_mark_local_does_not_create_or_corrupt_a_manifest(self):
        self.updater.mark_local('custom.txt')
        self.assertFalse((self.scores_dir / '.git-scores.json').exists())
        self.write_manifest(['existing.txt'])
        with patch('core.updater.os.replace', side_effect=PermissionError('locked')):
            with self.assertRaisesRegex(UpdateError, '本地曲谱'):
                self.updater.mark_local('existing.txt')
        self.assertEqual(self.updater.managed_score_names(), {'existing.txt'})

    def test_duplicate_windows_score_names_do_not_start_an_update(self):
        entries = [
            {'type': 'blob', 'mode': '100644', 'path': 'scores/' + name, 'size': 1, 'sha': 'a' * 40}
            for name in ('Song.mid', 'song.MID')
        ]
        with patch('core.updater._read_url', side_effect=[
                json.dumps({'object': {'type': 'commit', 'sha': 'b' * 40}}).encode(),
                json.dumps({'tree': entries, 'truncated': False}).encode()]):
            with self.assertRaisesRegex(UpdateError, '重复曲目'):
                self.updater.check_for_updates()
        self.write_manifest(['Song.mid', 'song.MID'])
        with self.assertRaisesRegex(UpdateError, '重复曲目'):
            self.updater.managed_score_names()

    def test_pinned_revision_is_used_for_tree_manifest_and_song(self):
        revision = 'a' * 40
        name, song = 'song.txt', b'1 2 3'
        manifest = json.dumps({'version': 1, 'scores': [name]}).encode()
        entries = [{'type': 'blob', 'mode': '100644', 'path': 'scores/' + file,
                    'size': len(data), 'sha': git_blob_sha(data)}
                   for file, data in ((name, song), ('.git-scores.json', manifest))]
        with patch('core.updater._read_url', side_effect=[
                json.dumps({'object': {'type': 'commit', 'sha': revision}}).encode(),
                json.dumps({'tree': entries, 'truncated': False}).encode(), manifest, song]) as request:
            check = self.updater.check_for_updates()
            self.assertEqual(check.added, (name,))
            self.updater.install_updates(check.updates, snapshot=check.snapshot)
            self.assertEqual((self.scores_dir / name).read_bytes(), song)
        for call in request.call_args_list[1:]:
            self.assertIn(revision, call.args[0])

    def test_incomplete_index_never_proposes_deletions(self):
        self.write_manifest(['old.txt'])
        manifest = json.dumps({'version': 1, 'scores': ['old.txt']}).encode()
        entries = [{'type': 'blob', 'mode': '100644', 'path': 'scores/' + file,
                    'size': len(data), 'sha': git_blob_sha(data)}
                   for file, data in (('other.txt', b'1'), ('.git-scores.json', manifest))]
        for truncated in (True, False):
            with patch('core.updater._read_url', side_effect=[
                    json.dumps({'object': {'type': 'commit', 'sha': 'b' * 40}}).encode(),
                    json.dumps({'tree': entries, 'truncated': truncated}).encode(), manifest]):
                with self.assertRaisesRegex(UpdateError, '不完整|不一致'):
                    self.updater.check_for_updates()

    def test_edits_after_preview_or_during_download_cancel_entire_batch(self):
        target = self.scores_dir / 'my.txt'
        self.write_manifest([target.name])
        for stage in ('preview', 'download'):
            target.write_bytes(b'1')
            incoming = self.remote(target.name, b'2')
            with patch('core.updater._fetch_remote_scores', return_value=(incoming,)):
                check = self.updater.check_for_updates()
            if stage == 'preview':
                target.write_bytes(b'2 3 4')

            def download(update):
                target.write_bytes(b'2 3 4')
                return b'2'
            with patch.object(self.updater, '_download', side_effect=download):
                with self.assertRaisesRegex(UpdateError, '已变化'):
                    self.updater.install_updates(check.updates, snapshot=check.snapshot)
            self.assertEqual(target.read_bytes(), b'2 3 4')

    def test_cancel_during_staging_leaves_removals_and_manifest_untouched(self):
        from threading import Event
        from core.update_http import UpdateCancelled
        cancel = Event()
        updater = ScoreUpdater(self.scores_dir, cancel=cancel)
        self.write_manifest(['old.txt'])
        (self.scores_dir / 'old.txt').write_bytes(b'1')
        with patch.object(updater, '_download', return_value=b'2'):
            with self.assertRaises(UpdateCancelled):
                updater.install_updates((self.remote('new.txt', b'2'),), lambda *_: cancel.set(),
                                        removed=('old.txt',))
        self.assertEqual(updater.managed_score_names(), {'old.txt'})
        self.assertEqual((self.scores_dir / 'old.txt').read_bytes(), b'1')
        self.assertFalse((self.scores_dir / 'new.txt').exists())
        self.assertFalse(list(self.scores_dir.glob('.update-*')))

    def test_score_made_local_during_download_is_not_overwritten(self):
        self.write_manifest(['song.txt'])
        path = self.scores_dir / 'song.txt'
        incoming = b'TITLE=remote\n2\n'

        def download(_update):
            path.write_bytes(b'TITLE=local\n1\n')
            self.updater.mark_local(path.name)
            return incoming

        with patch.object(self.updater, '_download', side_effect=download):
            with self.assertRaisesRegex(UpdateError, '清单已变化'):
                self.updater.install_updates((self.remote(path.name, incoming),))
        self.assertEqual(path.read_bytes(), b'TITLE=local\n1\n')
        self.assertEqual(self.updater.managed_score_names(), set())

    def test_copy_bundled_scores_omits_user_songs_and_backups(self):
        self.write_manifest(['built-in.txt'])
        (self.scores_dir / 'built-in.txt').write_bytes(b'TITLE=managed\n1\n')
        (self.scores_dir / 'local.txt').write_bytes(b'TITLE=local\n2\n')
        backups = self.scores_dir / '.update-backups'
        backups.mkdir()
        (backups / 'previous.txt').write_bytes(b'TITLE=previous\n3\n')
        destination = self.scores_dir / 'packaged'

        copy_bundled_scores(self.scores_dir, destination)

        self.assertEqual({path.name for path in destination.iterdir()},
                         {'built-in.txt', '.git-scores.json'})

    def test_check_detects_only_changed_or_missing_scores(self):
        same_data = b'TITLE=same\nBPM=60\n1 2\n'
        old_data = b'TITLE=changed\nBPM=60\n1\n'
        new_data = b'TITLE=changed\nBPM=60\n1 2\n'
        added_data = b'TITLE=added\nBPM=60\n3 4\n'
        (self.scores_dir / 'same.txt').write_bytes(same_data)
        (self.scores_dir / 'changed.txt').write_bytes(old_data)
        (self.scores_dir / 'custom.txt').write_bytes(b'TITLE=custom\nBPM=60\n5 6\n')
        self.write_manifest(['same.txt', 'changed.txt'])
        remote = (
            self.remote('same.txt', same_data),
            self.remote('added.txt', added_data),
            self.remote('changed.txt', new_data),
        )

        with patch('core.updater._fetch_remote_scores', return_value=remote):
            check = self.updater.check_for_updates()

        self.assertEqual(check.total, 3)
        self.assertEqual([item.name for item in check.updates], ['added.txt', 'changed.txt'])

    def test_check_reports_managed_scores_removed_from_remote(self):
        old_data = b'TITLE=old\nBPM=60\n1\n'
        custom_data = b'TITLE=custom\nBPM=60\n5 6\n'
        new_data = b'TITLE=new\nBPM=60\n3 4\n'
        (self.scores_dir / 'old.txt').write_bytes(old_data)
        (self.scores_dir / 'custom.txt').write_bytes(custom_data)
        self.write_manifest(['old.txt'])
        remote = (self.remote('new.txt', new_data),)

        with patch('core.updater._fetch_remote_scores', return_value=remote):
            check = self.updater.check_for_updates()

        self.assertEqual(check.updates, remote)
        self.assertEqual(check.removed, ('old.txt',))

    def test_case_only_remote_rename_syncs_without_losing_the_score(self):
        original = b'TITLE=same\nBPM=60\n1 2\n'
        changed = b'TITLE=same\nBPM=60\n1 2 3\n'
        local_path = self.scores_dir / 'Song.txt'
        remote_path = self.scores_dir / 'song.txt'
        local_path.write_bytes(original)
        self.write_manifest(['Song.txt'])
        case_insensitive = remote_path.exists()
        remote = (self.remote('song.txt', changed),)

        with (patch('core.updater._fetch_remote_scores', return_value=remote),
              patch.object(self.updater, '_download', return_value=changed)):
            check = self.updater.check_for_updates()
            result = self.updater.install_updates(check.updates, removed=check.removed)
            verified = self.updater.check_for_updates()

        self.assertEqual(check.updates, remote)
        self.assertEqual(check.local_conflicts, ())
        self.assertEqual(check.removed, () if case_insensitive else ('Song.txt',))
        self.assertEqual(remote_path.read_bytes(), changed)
        self.assertEqual((result.backup_dir / 'Song.txt').read_bytes(), original)
        self.assertEqual(verified, UpdateCheck(updates=(), total=1))

    def test_case_only_remote_rename_restores_a_missing_score(self):
        data = b'TITLE=restored\nBPM=60\n1 2\n'
        self.write_manifest(['Song.txt'])
        remote = (self.remote('song.txt', data),)

        with (patch('core.updater._fetch_remote_scores', return_value=remote),
              patch.object(self.updater, '_download', return_value=data)):
            check = self.updater.check_for_updates()
            result = self.updater.install_updates(check.updates, removed=check.removed)

        self.assertEqual(result.removed, ())
        self.assertEqual((self.scores_dir / 'song.txt').read_bytes(), data)
        self.assertEqual(self.updater.managed_score_names(), {'song.txt'})

    def test_install_removes_only_managed_scores_and_backs_them_up(self):
        old_data = b'TITLE=old\nBPM=60\n1\n'
        custom_data = b'TITLE=custom\nBPM=60\n5 6\n'
        new_data = b'TITLE=new\nBPM=60\n3 4\n'
        old_path = self.scores_dir / 'old.txt'
        custom_path = self.scores_dir / 'custom.txt'
        old_path.write_bytes(old_data)
        custom_path.write_bytes(custom_data)
        self.write_manifest(['old.txt'])
        remote = self.remote('new.txt', new_data)

        with patch.object(self.updater, '_download', return_value=new_data):
            result = self.updater.install_updates((remote,), removed=('old.txt',))

        self.assertFalse(old_path.exists())
        self.assertEqual(custom_path.read_bytes(), custom_data)
        self.assertEqual((self.scores_dir / 'new.txt').read_bytes(), new_data)
        self.assertEqual(result.removed, (old_path,))
        self.assertIsNotNone(result.backup_dir)
        self.assertEqual((result.backup_dir / 'old.txt').read_bytes(), old_data)
        manifest = json.loads((self.scores_dir / '.git-scores.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['scores'], ['new.txt'])

    def test_removing_missing_managed_score_updates_manifest(self):
        self.write_manifest(['missing.txt'])

        result = self.updater.install_updates((), removed=('missing.txt',))

        self.assertEqual(result.installed, ())
        self.assertEqual(result.removed, ())
        self.assertIsNotNone(result.backup_dir)
        manifest = json.loads((self.scores_dir / '.git-scores.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['scores'], [])

    def test_manifest_failure_rolls_back_updates_and_removals(self):
        first_old = b'TITLE=first\nBPM=60\n1\n'
        first_new = b'TITLE=first\nBPM=60\n1 2\n'
        removed_old = b'TITLE=removed\nBPM=60\n3\n'
        first_path = self.scores_dir / 'first.txt'
        removed_path = self.scores_dir / 'removed.txt'
        first_path.write_bytes(first_old)
        removed_path.write_bytes(removed_old)
        self.write_manifest(['first.txt', 'removed.txt'])
        real_replace = os.replace

        def fail_manifest(source, target):
            if Path(target).name == '.git-scores.json':
                raise OSError('manifest is locked')
            return real_replace(source, target)

        with (patch.object(self.updater, '_download', return_value=first_new),
              patch('core.updater.os.replace', side_effect=fail_manifest)):
            with self.assertRaisesRegex(UpdateError, '安装曲库更新失败'):
                self.updater.install_updates(
                    (self.remote('first.txt', first_new),), removed=('removed.txt',))

        self.assertEqual(first_path.read_bytes(), first_old)
        self.assertEqual(removed_path.read_bytes(), removed_old)
        manifest = json.loads((self.scores_dir / '.git-scores.json').read_text(encoding='utf-8'))
        self.assertEqual(set(manifest['scores']), {'first.txt', 'removed.txt'})

    def test_windows_crlf_checkout_matches_git_blob(self):
        data = b'TITLE=same\nBPM=60\n1 2\n'
        (self.scores_dir / 'same.txt').write_bytes(data.replace(b'\n', b'\r\n'))
        self.write_manifest(['same.txt'])
        remote = (self.remote('same.txt', data),)

        with patch('core.updater._fetch_remote_scores', return_value=remote):
            check = self.updater.check_for_updates()

        self.assertEqual(check.updates, ())

    def test_network_failure_is_reported_without_touching_scores(self):
        original = b'TITLE=local\nBPM=60\n1 2\n'
        (self.scores_dir / 'local.txt').write_bytes(original)

        with (patch('core.update_http.urlopen', side_effect=URLError('offline')) as opener,
              patch('core.update_http.time.sleep') as sleep):
            with self.assertRaisesRegex(UpdateError, '无法连接 GitHub.*曲库清单'):
                self.updater.check_for_updates()

        self.assertEqual(opener.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual((self.scores_dir / 'local.txt').read_bytes(), original)

    def test_score_read_retries_connection_reset(self):
        reset = URLError(ConnectionResetError(10054, 'connection reset'))
        with (patch('core.update_http.urlopen', side_effect=(
                reset, Response(b'{}', {'Content-Length': '2'}))) as opener,
              patch('core.update_http.time.sleep') as sleep):
            self.assertEqual(_read_url('https://github.com/scores', 10), b'{}')
        self.assertEqual(opener.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_score_read_retries_incomplete_response(self):
        with (patch('core.update_http.urlopen', side_effect=(
                Response(b'{', {'Content-Length': '2'}),
                Response(b'{}', {'Content-Length': '2'}))) as opener,
              patch('core.update_http.time.sleep')):
            self.assertEqual(_read_url('https://github.com/scores', 10), b'{}')
        self.assertEqual(opener.call_count, 2)

    def test_score_read_retries_incomplete_read_exception(self):
        with (patch('core.update_http.urlopen', side_effect=(
                IncompleteRead(b'{', 1), Response(b'{}', {'Content-Length': '2'}))) as opener,
              patch('core.update_http.time.sleep')):
            self.assertEqual(_read_url('https://github.com/scores', 10), b'{}')
        self.assertEqual(opener.call_count, 2)

    def test_score_download_retries_reset_and_verifies_blob(self):
        data = b'TITLE=new\nBPM=60\n1 2\n'
        reset = URLError(ConnectionResetError(10054, 'connection reset'))
        with (patch('core.update_http.urlopen', side_effect=(
                reset, Response(data, {'Content-Length': str(len(data))}))) as opener,
              patch('core.update_http.time.sleep')):
            self.assertEqual(self.updater._download(self.remote('new.txt', data)), data)
        self.assertEqual(opener.call_count, 2)

    def test_score_read_does_not_retry_rate_limit(self):
        error = HTTPError('https://github.com/scores', 429, 'Too Many Requests', {}, BytesIO())
        with (patch('core.update_http.urlopen', side_effect=error) as opener,
              patch('core.update_http.time.sleep') as sleep):
            with self.assertRaisesRegex(UpdateError, '请求过于频繁'):
                _read_url('https://github.com/scores', 10)
        self.assertEqual(opener.call_count, 1)
        sleep.assert_not_called()

    def test_install_backs_up_replaced_scores_and_keeps_custom_files(self):
        old_data = b'TITLE=changed\nBPM=60\n1\n'
        new_data = b'TITLE=changed\nBPM=60\n1 2\n'
        added_data = b'TITLE=added\nBPM=60\n3 4\n'
        custom_data = b'TITLE=custom\nBPM=60\n5 6\n'
        (self.scores_dir / 'changed.txt').write_bytes(old_data)
        (self.scores_dir / 'custom.txt').write_bytes(custom_data)
        self.write_manifest(['changed.txt'])
        updates = (
            self.remote('changed.txt', new_data),
            self.remote('added.txt', added_data),
        )
        progress = []

        with patch.object(self.updater, '_download', side_effect=[new_data, added_data]):
            result = self.updater.install_updates(updates, lambda *args: progress.append(args))

        self.assertEqual((self.scores_dir / 'changed.txt').read_bytes(), new_data)
        self.assertEqual((self.scores_dir / 'added.txt').read_bytes(), added_data)
        self.assertEqual((self.scores_dir / 'custom.txt').read_bytes(), custom_data)
        self.assertEqual([path.name for path in result.installed], ['changed.txt', 'added.txt'])
        self.assertIsNotNone(result.backup_dir)
        self.assertEqual((result.backup_dir / 'changed.txt').read_bytes(), old_data)
        self.assertEqual(progress, [(1, 2, 'changed.txt'), (2, 2, 'added.txt')])
        manifest = json.loads((self.scores_dir / '.git-scores.json').read_text(encoding='utf-8'))
        self.assertEqual(set(manifest['scores']), {'changed.txt', 'added.txt'})

    def test_checksum_failure_does_not_replace_any_scores(self):
        old_data = b'TITLE=changed\nBPM=60\n1\n'
        valid_data = b'TITLE=added\nBPM=60\n3 4\n'
        broken_data = b'TITLE=changed\nBPM=60\n1 2\n'
        (self.scores_dir / 'changed.txt').write_bytes(old_data)
        self.write_manifest(['changed.txt'])
        updates = (
            self.remote('added.txt', valid_data),
            self.remote('changed.txt', broken_data),
        )

        with patch('core.updater._read_url', side_effect=[valid_data, broken_data[:-1] + b'X']):
            with self.assertRaisesRegex(UpdateError, '校验值不匹配'):
                self.updater.install_updates(updates)

        self.assertEqual((self.scores_dir / 'changed.txt').read_bytes(), old_data)
        self.assertFalse((self.scores_dir / 'added.txt').exists())

    def test_unparseable_download_does_not_replace_existing_score(self):
        old_data = b'TITLE=changed\nBPM=60\n1\n'
        broken_data = b'not a supported score\n'
        (self.scores_dir / 'changed.txt').write_bytes(old_data)
        self.write_manifest(['changed.txt'])

        with patch.object(self.updater, '_download', return_value=broken_data):
            with self.assertRaisesRegex(UpdateError, '无法解析'):
                self.updater.install_updates((self.remote('changed.txt', broken_data),))

        self.assertEqual((self.scores_dir / 'changed.txt').read_bytes(), old_data)

    def test_replace_failure_rolls_back_earlier_files(self):
        first_old = b'TITLE=first\nBPM=60\n1\n'
        first_new = b'TITLE=first\nBPM=60\n1 2\n'
        second_new = b'TITLE=second\nBPM=60\n3 4\n'
        (self.scores_dir / 'first.txt').write_bytes(first_old)
        self.write_manifest(['first.txt', 'second.txt'])
        updates = (
            self.remote('first.txt', first_new),
            self.remote('second.txt', second_new),
        )
        real_replace = os.replace

        def fail_second(source, target):
            if Path(target).name == 'second.txt':
                raise OSError('file is locked')
            return real_replace(source, target)

        with (patch.object(self.updater, '_download', side_effect=[first_new, second_new]),
              patch('core.updater.os.replace', side_effect=fail_second)):
            with self.assertRaisesRegex(UpdateError, '安装曲库更新失败'):
                self.updater.install_updates(updates)

        self.assertEqual((self.scores_dir / 'first.txt').read_bytes(), first_old)
        self.assertFalse((self.scores_dir / 'second.txt').exists())
        manifest = json.loads((self.scores_dir / '.git-scores.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['scores'], ['first.txt', 'second.txt'])

    def test_local_same_name_is_reported_and_never_overwritten(self):
        local_data = b'TITLE=local version\nBPM=60\n5 6\n'
        remote_data = b'TITLE=git version\nBPM=60\n1 2\n'
        (self.scores_dir / 'shared.txt').write_bytes(local_data)
        remote = (self.remote('shared.txt', remote_data),)

        with patch('core.updater._fetch_remote_scores', return_value=remote):
            check = self.updater.check_for_updates()

        self.assertEqual(check.updates, ())
        self.assertEqual(check.local_conflicts, ('shared.txt',))
        self.assertEqual((self.scores_dir / 'shared.txt').read_bytes(), local_data)

    def test_new_git_score_is_added_to_manifest(self):
        data = b'TITLE=new git score\nBPM=60\n1 2\n'
        remote = self.remote('new.txt', data)

        with patch.object(self.updater, '_download', return_value=data):
            self.updater.install_updates((remote,))

        manifest = json.loads((self.scores_dir / '.git-scores.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['scores'], ['new.txt'])

    def test_same_name_added_during_download_aborts_install(self):
        managed = self.scores_dir / 'managed.txt'
        local = self.scores_dir / 'shared.txt'
        old_data = b'TITLE=managed\n1\n'
        local_data = b'TITLE=local\n5 6\n'
        new_data = b'TITLE=remote\n2 3\n'
        managed.write_bytes(old_data)
        self.write_manifest(['managed.txt'])
        updates = tuple(self.remote(name, new_data) for name in ('managed.txt', 'shared.txt'))

        def download(update):
            if update.name == local.name:
                local.write_bytes(local_data)
            return new_data

        with patch.object(self.updater, '_download', side_effect=download):
            with self.assertRaisesRegex(UpdateError, '本地同名曲谱 shared.txt 已保留'):
                self.updater.install_updates(updates)

        self.assertEqual(managed.read_bytes(), old_data)
        self.assertEqual(local.read_bytes(), local_data)
        self.assertEqual(self.updater._load_managed_scores(), {'managed.txt'})

    def test_corrupt_manifest_stops_update_before_download(self):
        original = b'TITLE=local\nBPM=60\n1 2\n'
        (self.scores_dir / 'song.txt').write_bytes(original)
        (self.scores_dir / '.git-scores.json').write_text('{broken', encoding='utf-8')
        remote = (self.remote('song.txt', b'TITLE=git\nBPM=60\n3 4\n'),)

        with patch.object(self.updater, '_download') as download:
            with self.assertRaisesRegex(UpdateError, '清单格式损坏'):
                self.updater.install_updates(remote)

        download.assert_not_called()
        self.assertEqual((self.scores_dir / 'song.txt').read_bytes(), original)
