"""客户端在线激活与启动复核（配合在线激活服务器）。"""
from __future__ import annotations

import hashlib
import hmac
import json
import urllib.error
import urllib.request
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit

from core.license import (
    ACTIVATION_URL,
    CARD_PREFIX,
    OFFLINE_GRACE_DAYS,
    ONLINE_REQUIRED,
    License,
    LicenseError,
    _marker_entropy,
    _open_marker,
    _seal_marker,
    _storage_dir,
    get_machine_code,
    license_path,
    load_license,
    save_license,
    stored_license_code,
)
from core.obf import decode as _deobf
from core.version import __version__

# 与服务端 config.json / server.py 保持一致的客户端请求签名密钥（仅防脚本伪造请求，已混淆存储）
_CLIENT_SECRET = _deobf('PlTyeNdTyX5vWvJEhwqZKW1aoRHUDpgoYgynQYAOyX1oWPQS')
_LAST_ONLINE_FILE = 'last-online.txt'


def client_signature(raw_body: bytes) -> str:
    """对请求体做 HMAC-SHA256，服务端据此拒绝非官方客户端伪造的激活/校验请求。"""
    return hmac.new(_CLIENT_SECRET.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()


def _post(path: str, payload: dict, timeout: float = 6) -> dict:
    if not ACTIVATION_URL:
        raise LicenseError('未配置在线激活服务器')
    parts = urlsplit(ACTIVATION_URL)
    query = urlencode(parse_qsl(parts.query))
    url = f'{parts.scheme}://{parts.netloc}{path}' + (f'?{query}' if query else '')
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')
    request = urllib.request.Request(
        url,
        data=body,
        headers={'Content-Type': 'application/json', 'X-DH-Signature': client_signature(body)},
        method='POST',
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def _mark_online_ok() -> None:
    folder = _storage_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / _LAST_ONLINE_FILE).write_text(_seal_marker(date.today().isoformat()) + '\n', encoding='ascii')


def activate_online(card: str, *, machine: str | None = None, timeout: float = 8) -> License:
    """将卡密与本机机器码提交服务器，换取服务器签发的单机授权。"""
    if not ONLINE_REQUIRED:
        return save_license(card, machine=machine)
    current = (machine or get_machine_code()).upper()
    try:
        data = _post('/api/activate', {
            'card': card.strip(), 'machine': current, 'version': __version__,
        }, timeout)
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read().decode('utf-8')).get('message', '')
        except (ValueError, UnicodeDecodeError):
            message = ''
        raise LicenseError(message or f'激活服务器返回错误 {exc.code}') from exc
    except Exception as exc:
        raise LicenseError('无法连接激活服务器，请检查网络后重试') from exc
    if not data.get('ok'):
        raise LicenseError(data.get('message', '激活失败'))
    lic = save_license(data['code'], machine=current)
    _mark_online_ok()
    return lic


def _stored_code() -> str:
    return stored_license_code()


def check_on_startup(timeout: float = 4) -> tuple[bool, str]:
    """启动前在线复核；返回 (是否允许启动, 失败原因)。"""
    if not ONLINE_REQUIRED:
        return True, ''
    lic = load_license()
    if lic is None:
        return False, ''
    try:
        data = _post('/api/validate', {'code': _stored_code()}, timeout)
    except Exception:
        marker = _storage_dir() / _LAST_ONLINE_FILE
        if not marker.is_file():
            return False, '首次激活需要联网，请连接网络后重试'
        try:
            last = date.fromisoformat(_open_marker(marker.read_text(encoding='ascii')))
        except (OSError, ValueError, LicenseError):
            return False, '无法确认在线授权状态，请联网重试'
        if (date.today() - last).days > OFFLINE_GRACE_DAYS:
            return False, f'已超过 {OFFLINE_GRACE_DAYS} 天未联网验证，请连接网络后重试'
        return True, ''
    if data.get('valid'):
        _mark_online_ok()
        return True, ''
    try:
        license_path().unlink()
    except OSError:
        pass
    return False, data.get('reason', '授权已失效，请重新激活')
