"""Bounded, cancellable HTTPS transfers shared by program and library updates."""
from __future__ import annotations

import re
import time
from http.client import IncompleteRead
from threading import Event
from typing import Callable, TypeVar
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPOSITORY = 'DamonBBQ/shushu-s-harmonica'
API = f'https://api.github.com/repos/{REPOSITORY}'
RAW = f'https://raw.githubusercontent.com/{REPOSITORY}'
RELEASES = f'https://github.com/{REPOSITORY}/releases'
_HOSTS = {'api.github.com', 'github.com', 'raw.githubusercontent.com',
          'release-assets.githubusercontent.com', 'objects.githubusercontent.com'}
_RETRYABLE = {408, 425, 500, 502, 503, 504}
T = TypeVar('T')


class UpdateError(RuntimeError):
    pass


class UpdateCancelled(UpdateError):
    def __init__(self):
        super().__init__('已取消更新')


def checkpoint(cancel: Event | None):
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled()


def safe_component(name: str) -> bool:
    """Use Windows filename rules on every host, including when preparing a ZIP."""
    return bool(name and not name.endswith((' ', '.'))
                and not re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
                and not re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]',
                                     name.split('.')[0].rstrip(), re.IGNORECASE))


def _validate_url(url: str):
    parsed = urlsplit(url)
    if parsed.netloc.lower() not in _HOSTS or parsed.scheme != 'https':
        raise UpdateError('更新地址不属于 GitHub，已中止连接')


class _GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urlopen(request, *, timeout):
    _validate_url(request.full_url)
    return build_opener(_GitHubRedirect()).open(request, timeout=timeout)


def retry(operation: Callable[[], T], resource: str, cancel: Event | None = None,
          *, allow_missing=False) -> T:
    for attempt in range(3):
        checkpoint(cancel)
        try:
            return operation()
        except HTTPError as exc:
            exc.close()
            if allow_missing and exc.code == 404:
                raise
            if exc.code in (403, 429):
                raise UpdateError(f'GitHub 暂时拒绝访问（{resource}，可能请求过于频繁），请稍后重试') from exc
            if exc.code not in _RETRYABLE or attempt == 2:
                raise UpdateError(f'更新服务器返回 HTTP {exc.code}（{resource}）') from exc
        except (URLError, OSError, IncompleteRead) as exc:
            if attempt == 2:
                if isinstance(exc, IncompleteRead):
                    raise UpdateError(f'{resource}下载不完整，请重新检查更新') from exc
                raise UpdateError(f'无法连接 GitHub 更新服务器（{resource}）：{getattr(exc, "reason", exc)}') from exc
        if cancel is None:
            time.sleep(2 ** attempt)
        else:
            cancel.wait(2 ** attempt)
    raise AssertionError('unreachable')


def read_url(url: str, limit: int, *, accept: str | None = None, resource='更新数据',
             allow_missing=False, cancel: Event | None = None) -> bytes:
    headers = {'User-Agent': 'HarmonicaPlayer-Updater', 'Cache-Control': 'no-cache'}
    if accept:
        headers['Accept'] = accept

    def read():
        with urlopen(Request(url, headers=headers), timeout=12) as response:
            declared = response.headers.get('Content-Length')
            expected = int(declared) if declared and declared.isdigit() else None
            if expected is not None and expected > limit:
                raise UpdateError(f'{resource}超过允许大小，已取消下载')
            data = bytearray()
            while len(data) <= limit:
                checkpoint(cancel)
                chunk = response.read(min(65536, limit + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            if len(data) > limit:
                raise UpdateError(f'{resource}超过允许大小，已取消下载')
            if expected is not None and len(data) != expected:
                raise IncompleteRead(b'', max(0, expected - len(data)))
            return bytes(data)

    return retry(read, resource, cancel, allow_missing=allow_missing)
