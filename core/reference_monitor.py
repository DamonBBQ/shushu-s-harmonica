from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

REFERENCE_CHECK_INTERVAL_SECONDS = 6 * 60 * 60
REFERENCE_RETRY_SECONDS = 15 * 60
_MAX_RESPONSE_BYTES = 256 * 1024
_MAX_HISTORY_BYTES = 512 * 1024
_REPOSITORY_PART = re.compile(r'[A-Za-z0-9_.-]+')
_COMMIT_SHA = re.compile(r'[0-9a-fA-F]{40}')


@dataclass(frozen=True)
class ReferenceTarget:
    key: str
    owner: str
    repo: str
    kind: str = 'commit'
    branch: str = 'main'
    label: str = ''

    def __post_init__(self):
        if not self.key or not _REPOSITORY_PART.fullmatch(self.key):
            raise ValueError('参考项目标识无效')
        if not _REPOSITORY_PART.fullmatch(self.owner) or not _REPOSITORY_PART.fullmatch(self.repo):
            raise ValueError('参考仓库名称无效')
        if self.kind not in ('commit', 'release'):
            raise ValueError('参考项目检查类型无效')
        if self.kind == 'commit' and not self.branch:
            raise ValueError('参考项目分支不能为空')

    @property
    def repository(self) -> str:
        return f'{self.owner}/{self.repo}'

    @property
    def web_url(self) -> str:
        return f'https://github.com/{self.repository}'

    @property
    def api_url(self) -> str:
        root = f'https://api.github.com/repos/{self.owner}/{self.repo}'
        if self.kind == 'release':
            return f'{root}/releases/latest'
        return f'{root}/commits?per_page=1&sha={quote(self.branch, safe="")}'


DEFAULT_TARGETS = (
    ReferenceTarget('application', 'DamonBBQ', 'shushu-s-harmonica', 'release', label='本项目'),
    ReferenceTarget(
        'harmonica-workshop', '2776525655', 'delta-force-harmonica-tool',
        label='口琴工坊',
    ),
    ReferenceTarget(
        'delta-harmonica-player', 'hcst06', 'DeltaHarmonicaPlayer',
        label='DeltaHarmonicaPlayer',
    ),
    ReferenceTarget(
        'harmonica-script', 'LianZiZhou', 'HarmonicaScript',
        label='HarmonicaScript',
    ),
    ReferenceTarget(
        'meowfield-midi', 'Tsundeer', 'MeowField_MidiLibrary',
        label='MeowField MIDI Library',
    ),
    ReferenceTarget(
        'delta-community-scores', 'JikoSchnee', 'delta-harmonica-macro',
        label='三角洲社区曲谱',
    ),
)


@dataclass(frozen=True)
class ReferenceSnapshot:
    target_key: str
    identifier: str
    etag: str = ''
    checked_at: str = ''


@dataclass(frozen=True)
class ReferenceCheckResult:
    target_key: str
    repository: str
    label: str
    status: str
    identifier: str = ''
    previous_identifier: str = ''
    checked_at: str = ''
    error: str = ''
    retry_after: int = 0
    url: str = ''
    etag: str = ''


@dataclass(frozen=True)
class ReferenceCheckReport:
    checked_at: str
    trigger: str
    results: tuple[ReferenceCheckResult, ...]

    @property
    def changed_count(self) -> int:
        return sum(result.status == 'changed' for result in self.results)

    @property
    def error_count(self) -> int:
        return sum(result.status in ('error', 'not_found', 'cancelled') for result in self.results)

    @property
    def success_count(self) -> int:
        return sum(result.status in ('initial', 'unchanged', 'changed') for result in self.results)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _NotModified(Exception):
    pass


class _NotFound(Exception):
    pass


class _RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__('GitHub 接口限流')
        self.retry_after = retry_after


class _RemoteError(Exception):
    def __init__(self, message: str, *, retryable: bool = False, code: int = 0):
        super().__init__(message)
        self.retryable = retryable
        self.code = code


def utc_timestamp(now: float | None = None) -> str:
    value = time.time() if now is None else now
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec='seconds')


class ReferenceMonitor:
    def __init__(
        self,
        targets: tuple[ReferenceTarget, ...] = DEFAULT_TARGETS,
        *,
        opener=None,
        timeout: float = 8.0,
        max_attempts: int = 2,
        retry_delay: float = 1.0,
        max_bytes: int = _MAX_RESPONSE_BYTES,
        sleep=time.sleep,
    ):
        if not targets or len({target.key for target in targets}) != len(targets):
            raise ValueError('参考项目清单为空或包含重复标识')
        if timeout <= 0 or max_attempts < 1 or max_bytes <= 0:
            raise ValueError('参考项目检查参数无效')
        self.targets = tuple(targets)
        self._opener = opener if opener is not None else build_opener(_NoRedirect())
        self._timeout = timeout
        self._max_attempts = max_attempts
        self._retry_delay = retry_delay
        self._max_bytes = max_bytes
        self._sleep = sleep

    def check(
        self,
        previous: Mapping[str, ReferenceSnapshot] | None = None,
        *,
        trigger: str = 'scheduled',
        stop_event=None,
        now: float | None = None,
    ) -> ReferenceCheckReport:
        previous = previous or {}
        checked_at = utc_timestamp(now)
        results = []
        for target in self.targets:
            if stop_event is not None and stop_event.is_set():
                results.append(ReferenceCheckResult(
                    target.key, target.repository, target.label or target.repo, 'cancelled',
                    checked_at=checked_at, error='检查已取消', url=target.web_url,
                ))
                continue
            results.append(self._check_target(target, previous.get(target.key), checked_at, stop_event))
        return ReferenceCheckReport(checked_at, trigger, tuple(results))

    def _check_target(self, target: ReferenceTarget, previous: ReferenceSnapshot | None,
                      checked_at: str, stop_event) -> ReferenceCheckResult:
        etag = previous.etag if previous is not None else ''
        last_error: _RemoteError | None = None
        for attempt in range(self._max_attempts):
            if stop_event is not None and stop_event.is_set():
                return self._result(target, 'cancelled', checked_at, error='检查已取消')
            try:
                payload, response_etag = self._request(target, etag)
            except _NotModified:
                return self._result(
                    target, 'unchanged', checked_at,
                    identifier=previous.identifier if previous else '',
                    previous_identifier=previous.identifier if previous else '',
                    etag=etag,
                )
            except _NotFound:
                message = 'GitHub 上没有最新 Release' if target.kind == 'release' else 'GitHub 上找不到该分支'
                return self._result(target, 'not_found', checked_at, error=message)
            except _RateLimited as exc:
                return self._result(
                    target, 'error', checked_at, error='GitHub 接口限流，稍后重试',
                    retry_after=exc.retry_after,
                )
            except _RemoteError as exc:
                last_error = exc
                if not exc.retryable or attempt + 1 >= self._max_attempts:
                    return self._result(target, 'error', checked_at, error=str(exc))
                self._sleep(self._retry_delay)
                continue

            try:
                identifier = self._identifier(target, payload)
            except ValueError as exc:
                return self._result(target, 'error', checked_at, error=str(exc))
            previous_identifier = previous.identifier if previous else ''
            if not previous_identifier:
                status = 'initial'
            elif identifier == previous_identifier:
                status = 'unchanged'
            else:
                status = 'changed'
            return self._result(
                target, status, checked_at, identifier=identifier,
                previous_identifier=previous_identifier, etag=response_etag,
            )
        return self._result(target, 'error', checked_at, error=str(last_error or '检查失败'))

    def _result(self, target: ReferenceTarget, status: str, checked_at: str, *,
                identifier: str = '', previous_identifier: str = '', etag: str = '',
                error: str = '', retry_after: int = 0) -> ReferenceCheckResult:
        return ReferenceCheckResult(
            target.key, target.repository, target.label or target.repo, status,
            identifier, previous_identifier, checked_at, error, retry_after, target.web_url, etag,
        )

    def _request(self, target: ReferenceTarget, etag: str) -> tuple[Any, str]:
        headers = {
            'Accept': 'application/vnd.github+json',
            'User-Agent': 'shushu-s-harmonica-reference-monitor',
        }
        if etag:
            headers['If-None-Match'] = etag
        request = Request(target.api_url, headers=headers)
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                status = getattr(response, 'status', 200)
                if status != 200:
                    raise _RemoteError(f'GitHub 返回 HTTP {status}', code=status)
                content_length = response.headers.get('Content-Length', '')
                if content_length.isdigit() and int(content_length) > self._max_bytes:
                    raise _RemoteError('GitHub 响应超过允许大小')
                data = response.read(self._max_bytes + 1)
                response_etag = response.headers.get('ETag', '')
        except HTTPError as exc:
            if exc.code == 304:
                raise _NotModified from exc
            if exc.code == 404:
                raise _NotFound from exc
            if exc.code in (403, 429):
                raise _RateLimited(self._retry_after(exc.headers)) from exc
            raise _RemoteError(
                f'GitHub 返回 HTTP {exc.code}',
                retryable=500 <= exc.code < 600,
                code=exc.code,
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise _RemoteError(f'无法连接 GitHub：{getattr(exc, "reason", exc)}', retryable=True) from exc
        if len(data) > self._max_bytes:
            raise _RemoteError('GitHub 响应超过允许大小')
        try:
            payload = json.loads(data.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _RemoteError('GitHub 响应不是有效 JSON') from exc
        return payload, response_etag

    @staticmethod
    def _identifier(target: ReferenceTarget, payload: Any) -> str:
        if target.kind == 'commit':
            if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
                raise ValueError('GitHub 提交清单格式不正确')
            identifier = payload[0].get('sha')
        else:
            if not isinstance(payload, dict):
                raise ValueError('GitHub Release 格式不正确')
            identifier = payload.get('tag_name')
        if not isinstance(identifier, str) or not identifier or len(identifier) > 200:
            raise ValueError('GitHub 返回的版本标识无效')
        if target.kind == 'commit' and not _COMMIT_SHA.fullmatch(identifier):
            raise ValueError('GitHub 返回的提交校验值无效')
        return identifier

    @staticmethod
    def _retry_after(headers) -> int:
        value = headers.get('Retry-After', '') if headers is not None else ''
        if isinstance(value, str) and value.isdigit():
            return max(0, int(value))
        if isinstance(value, str):
            try:
                parsed = parsedate_to_datetime(value)
            except (TypeError, ValueError, OverflowError):
                return 0
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return max(0, int(parsed.timestamp() - time.time()))
        return 0


def load_reference_snapshots(path: str | Path) -> dict[str, ReferenceSnapshot]:
    try:
        payload = json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict) or payload.get('version') != 1 or not isinstance(payload.get('sources'), dict):
        return {}
    snapshots: dict[str, ReferenceSnapshot] = {}
    for key, values in payload['sources'].items():
        if not isinstance(key, str) or not isinstance(values, dict):
            continue
        identifier = values.get('identifier')
        etag = values.get('etag', '')
        checked_at = values.get('checked_at', '')
        if not isinstance(identifier, str) or not identifier:
            continue
        if not isinstance(etag, str) or not isinstance(checked_at, str):
            continue
        snapshots[key] = ReferenceSnapshot(key, identifier, etag, checked_at)
    return snapshots


def save_reference_snapshots(path: str | Path, snapshots: Mapping[str, ReferenceSnapshot]) -> None:
    path = Path(path)
    payload = {
        'version': 1,
        'sources': {key: asdict(value) for key, value in sorted(snapshots.items())},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.reference-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as target:
            json.dump(payload, target, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def append_reference_history(path: str | Path, report: ReferenceCheckReport) -> None:
    path = Path(path)
    line = json.dumps(report.to_dict(), ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n'
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.exists() and path.stat().st_size + len(line.encode('utf-8')) > _MAX_HISTORY_BYTES:
            os.replace(path, path.with_name(path.name + '.1'))
    except OSError:
        pass
    with path.open('a', encoding='utf-8') as target:
        target.write(line)


def read_reference_history(path: str | Path, limit: int = 50) -> list[str]:
    path = Path(path)
    lines: list[str] = []
    candidates = [path.with_name(path.name + '.1'), path]
    for candidate in candidates:
        try:
            raw_lines = candidate.read_text(encoding='utf-8').splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for raw in raw_lines:
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict) or not isinstance(payload.get('results'), list):
                continue
            stamp = str(payload.get('checked_at', ''))
            trigger = str(payload.get('trigger', 'scheduled'))
            for result in payload['results']:
                if not isinstance(result, dict):
                    continue
                label = str(result.get('label') or result.get('repository') or result.get('target_key') or '?')
                status = str(result.get('status', ''))
                identifier = str(result.get('identifier', ''))
                previous = str(result.get('previous_identifier', ''))
                error = str(result.get('error', ''))
                if status == 'changed':
                    detail = f'{previous or "无"} → {identifier}'
                elif status in ('initial', 'unchanged'):
                    detail = identifier or '无变更'
                elif status == 'cancelled':
                    detail = '已取消'
                else:
                    detail = error or status
                lines.append(f'{stamp} [{trigger}] {label}: {detail}')
    return lines[-max(1, limit):]


def retry_delay_for_report(report: ReferenceCheckReport) -> int:
    retry_after = max((result.retry_after for result in report.results), default=0)
    if retry_after or report.error_count:
        return max(REFERENCE_RETRY_SECONDS, retry_after)
    return REFERENCE_CHECK_INTERVAL_SECONDS


def seconds_until_next_check(last_attempt_at: float | None, *, now: float | None = None) -> int:
    if last_attempt_at is None:
        return 0
    current = time.time() if now is None else now
    return max(0, int(last_attempt_at + REFERENCE_CHECK_INTERVAL_SECONDS - current))
