"""商业版单机授权：硬件指纹绑定 + RSA/SHA-256 签名激活码 / 通用卡密。

支持两种售卖方式：
1. 专属激活码 DH1：卖家按买家机器码签发，绑定机器后发回（最严格）。
2. 通用卡密 DHK1：卖家预生成一批卡密，买家自行粘贴激活，程序自动绑定本机，
   无需买家发机器码；授权文件保存在 ProgramData，转发程序目录给别人无效。
   （离线模式下无法阻止买家主动转发未使用的卡密本身，需在线激活服务器才能彻底杜绝。）

私钥只存在于卖家工具中，客户端仅内置公钥；授权文件不随程序目录转发。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from core.license_keys import PUBLIC_KEY_E, PUBLIC_KEY_N

COMMERCIAL_EDITION = True
# 打包后的商业版禁用内置更新中心：避免买家一键更新覆盖授权逻辑，也避免本地文件被安全软件锁死。
# 源码运行时保持开启，以便回归测试覆盖更新中心逻辑。
UPDATES_ENABLED = not (COMMERCIAL_EDITION and getattr(sys, 'frozen', False))

CODE_PREFIX = 'DH1'
CARD_PREFIX = 'DHK1'
# 在线激活服务器地址（部署后填入；可用环境变量 DH_ACTIVATION_URL 覆盖用于本地调试）
ACTIVATION_URL = os.environ.get(
    'DH_ACTIVATION_URL',
    'https://harmonica-license.app.workbuddy.host/?sharecode=5OFGQKCN6I',
).rstrip('/')
# 已配置在线服务器时，通用卡密必须经服务器绑定，禁止本地离线激活绕过一机一码
ONLINE_REQUIRED = bool(ACTIVATION_URL) and os.environ.get('DH_ALLOW_OFFLINE_CARD') != '1'
OFFLINE_GRACE_DAYS = 30
MACHINE_RE = re.compile(r'^[0-9A-F]{4}(?:-[0-9A-F]{4}){3}$')
# EMSA-PKCS1-v1_5 DigestInfo 前缀 (SHA-256)
_DIGEST_INFO_PREFIX = bytes.fromhex('3031300d060960864801650304020105000420')
_FINGERPRINT_SALT = b'delta-harmonica-commercial-license-v1'
_CARD_BIND_SALT = b'delta-harmonica-card-binding-v1'
_NO_WINDOW = 0x08000000
_APP_DIR = 'DeltaHarmonica'
_LICENSE_FILE = 'license.key'
_LAST_SEEN_FILE = 'last-seen.txt'
_LAST_ONLINE_FILE = 'last-online.txt'


class LicenseError(Exception):
    """授权无效、过期或与本机不匹配。"""


@dataclass(frozen=True)
class License:
    machine: str
    expires: str
    buyer: str
    serial: str
    source: str = ''


@dataclass(frozen=True)
class Card:
    key: str
    expires: str
    buyer: str


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _b64url_decode(text: str) -> bytes:
    if not re.fullmatch(r'[A-Za-z0-9_-]+', text):
        raise LicenseError('激活码格式不正确')
    raw = base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))
    if base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii') != text:
        raise LicenseError('激活码格式不正确')
    return raw


def _digest_info(plain: bytes) -> bytes:
    return _DIGEST_INFO_PREFIX + hashlib.sha256(plain).digest()


def _rsa_sign(plain: bytes, private_n: int, private_d: int) -> bytes:
    """PKCS#1 v1.5 + SHA-256 签名（仅卖家工具使用）。"""
    size = (private_n.bit_length() + 7) // 8
    encoded = _digest_info(plain)
    if len(encoded) + 11 > size:
        raise ValueError('RSA 密钥长度不足')
    em = b'\x00\x01' + b'\xff' * (size - len(encoded) - 3) + b'\x00' + encoded
    return pow(int.from_bytes(em, 'big'), private_d, private_n).to_bytes(size, 'big')


def _rsa_verify(plain: bytes, signature: bytes, public_n: int, public_e: int) -> bool:
    size = (public_n.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    value = int.from_bytes(signature, 'big')
    if value >= public_n:
        return False
    em = pow(value, public_e, public_n).to_bytes(size, 'big')
    expected = b'\x00\x01' + b'\xff' * (size - len(_digest_info(plain)) - 3) + b'\x00' + _digest_info(plain)
    return hmac.compare_digest(em, expected)


def _sign_payload(payload: dict, prefix: str, private_file: str | Path) -> str:
    """用卖家私钥签发 DH1 专属激活码或 DHK1 通用卡密。"""
    data = json.loads(Path(private_file).read_text(encoding='utf-8-sig'))
    private_n = int(data['n'], 16)
    private_d = int(data['d'], 16)
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')
    signed_part = f'{prefix}.{_b64url_encode(body)}'.encode('ascii')
    signature = _rsa_sign(signed_part, private_n, private_d)
    return f'{prefix}.{_b64url_encode(body)}.{_b64url_encode(signature)}'


def _signed_payload(text: str, prefix: str) -> dict:
    """校验签名并返回 payload。"""
    if not isinstance(text, str):
        raise LicenseError('授权内容为空')
    segments = text.strip().split('.')
    if len(segments) != 3 or segments[0] != prefix:
        raise LicenseError('激活码格式不正确')
    try:
        body = _b64url_decode(segments[1])
        signature = _b64url_decode(segments[2])
    except Exception as exc:
        raise LicenseError('激活码已损坏') from exc
    signed_part = f'{prefix}.{segments[1]}'.encode('ascii')
    if not _rsa_verify(signed_part, signature, int(PUBLIC_KEY_N, 16), int(PUBLIC_KEY_E, 16)):
        raise LicenseError('激活码校验失败，非本软件官方授权')
    try:
        payload = json.loads(body.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LicenseError('激活码内容无效') from exc
    return payload


def _check_expiry(expires: str, today: date) -> None:
    if expires == '永久':
        return
    try:
        expiry = date.fromisoformat(expires)
    except ValueError as exc:
        raise LicenseError('激活码有效期无效') from exc
    if today > expiry:
        raise LicenseError('授权已到期，请联系卖家续费')


def _registry_value(subkey: str, name: str) -> str:
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey) as key:
        value, _ = winreg.QueryValueEx(key, name)
    return str(value).strip()


def _powershell_scalar(expression: str) -> str:
    try:
        raw = subprocess.check_output(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', expression],
            creationflags=_NO_WINDOW,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    return raw.decode('utf-8', 'ignore').strip()


def _collect_hardware_parts() -> list[str]:
    """采集稳定且能区分不同电脑的硬件标识。"""
    parts: list[str] = []
    try:
        parts.append(_registry_value(r'SOFTWARE\Microsoft\Windows NT\CurrentVersion', 'MachineGuid'))
    except OSError:
        pass
    script = (
        '(Get-CimInstance -ClassName Win32_ComputerSystemProduct).UUID;'
        '(Get-CimInstance -ClassName Win32_Processor | Select-Object -First 1).ProcessorId;'
        '(Get-CimInstance -ClassName Win32_DiskDrive | Where-Object {$_.Index -eq 0}).SerialNumber'
    )
    parts.extend(_powershell_scalar(script).splitlines())
    cleaned = []
    for item in parts:
        item = re.sub(r'[^0-9A-Za-z-]', '', item.upper())
        if len(item) >= 6 and item not in cleaned:
            cleaned.append(item)
    return cleaned


def format_machine_code(digest_hex: str) -> str:
    raw = digest_hex.upper().replace('-', '')[:16]
    if len(raw) != 16:
        raise ValueError('机器码长度不足')
    return '-'.join(raw[i:i + 4] for i in range(0, 16, 4))


def get_machine_code(parts: list[str] | None = None) -> str:
    """返回本机唯一的机器码，形如 XXXX-XXXX-XXXX-XXXX。"""
    if parts is None:
        parts = _collect_hardware_parts()
    if len(parts) < 2:
        raise LicenseError('无法读取本机硬件信息，请在 Windows 桌面版运行')
    payload = _FINGERPRINT_SALT + b'|'.join(p.encode('ascii') for p in sorted(parts))
    return format_machine_code(hashlib.sha256(payload).hexdigest())


def make_code(payload: dict, private_file: str | Path) -> str:
    """卖家签发绑定机器码的专属激活码（仅 tools/license_tool.py 调用）。"""
    return _sign_payload(payload, CODE_PREFIX, private_file)


def make_card(payload: dict, private_file: str | Path) -> str:
    """卖家预生成不绑定机器码的通用卡密（仅 tools/license_tool.py 调用）。"""
    return _sign_payload(payload, CARD_PREFIX, private_file)


def new_card_key() -> str:
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    return ''.join(secrets.choice(alphabet) for _ in range(12))


def verify_code(code: str, *, machine: str | None = None, today: date | None = None, check_time: bool = True) -> License:
    """校验 DH1 专属激活码的签名、机器绑定与有效期。"""
    payload = _signed_payload(code, CODE_PREFIX)
    if payload.get('v') != 1:
        raise LicenseError('激活码版本不受支持')
    expected_machine = (machine or get_machine_code()).upper()
    if str(payload.get('m', '')).upper() != expected_machine:
        raise LicenseError('此激活码绑定的是另一台电脑，无法在本机使用')
    expires = str(payload.get('e', ''))
    if check_time:
        now = today or date.today()
        _check_expiry(expires, now)
        _check_clock_rollback(now)
    return License(
        machine=expected_machine,
        expires=expires,
        buyer=str(payload.get('b', '')),
        serial=str(payload.get('s', '')),
        source='专属激活码',
    )


def verify_card(card: str, *, today: date | None = None, check_time: bool = True) -> Card:
    """校验 DHK1 通用卡密的签名与有效期（不检查机器码）。"""
    payload = _signed_payload(card, CARD_PREFIX)
    if payload.get('v') != 2:
        raise LicenseError('卡密版本不受支持')
    expires = str(payload.get('e', ''))
    if check_time:
        now = today or date.today()
        _check_expiry(expires, now)
        _check_clock_rollback(now)
    return Card(
        key=str(payload.get('k', '')),
        expires=expires,
        buyer=str(payload.get('b', '')),
    )


def _card_binding_digest(card: str, machine: str) -> str:
    return hashlib.sha256(_CARD_BIND_SALT + b'|' + card.strip().encode('ascii') + b'|' + machine.encode('ascii')).hexdigest()


def save_license(code: str, *, machine: str | None = None) -> License:
    """激活并保存本机授权；DHK1 卡密会自动与当前机器绑定。"""
    code = code.strip()
    current = (machine or get_machine_code()).upper()
    if code.startswith(CARD_PREFIX + '.'):
        if ONLINE_REQUIRED:
            raise LicenseError('卡密必须通过在线激活服务器验证，请检查网络后重试')
        card = verify_card(code)
        binding = '\n'.join((code, current, _card_binding_digest(code, current))) + '\n'
        lic = License(machine=current, expires=card.expires, buyer=card.buyer,
                      serial=card.key, source='通用卡密')
    else:
        lic = verify_code(code, machine=current)
        binding = code + '\n'
    folder = _storage_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / _LICENSE_FILE
    temp = path.with_suffix('.tmp')
    temp.write_text(binding, encoding='ascii')
    os.replace(temp, path)
    (folder / _LAST_SEEN_FILE).write_text(date.today().isoformat() + '\n', encoding='ascii')
    return lic


def _storage_dir() -> Path:
    base = os.environ.get('PROGRAMDATA') or os.environ.get('LOCALAPPDATA') or str(Path.home())
    return Path(base) / _APP_DIR


def license_path() -> Path:
    return _storage_dir() / _LICENSE_FILE


def _check_clock_rollback(today: date) -> None:
    """检测系统时间被回拨到上次运行之前，防止离线授权被无限续期。"""
    marker = _storage_dir() / _LAST_SEEN_FILE
    if not marker.is_file():
        return
    try:
        last = date.fromisoformat(marker.read_text(encoding='ascii').strip())
    except (OSError, ValueError):
        return
    if today + timedelta(days=1) < last:
        raise LicenseError('检测到系统时间异常，请联系卖家处理')


def load_license(*, machine: str | None = None) -> License | None:
    path = license_path()
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding='ascii').strip()
        lines = text.splitlines()
        if lines and lines[0].strip().startswith(CARD_PREFIX + '.'):
            if len(lines) != 3:
                return None
            card, bound_machine, digest = (line.strip() for line in lines)
            current = (machine or get_machine_code()).upper()
            if bound_machine.upper() != current:
                return None
            if not hmac.compare_digest(digest, _card_binding_digest(card, current)):
                return None
            info = verify_card(card)
            return License(machine=current, expires=info.expires, buyer=info.buyer,
                           serial=info.key, source='通用卡密')
        return verify_code(text, machine=machine)
    except (OSError, LicenseError, UnicodeDecodeError):
        return None


def activate_or_exit() -> License | None:
    """程序启动入口：返回有效授权，或返回 None 表示用户放弃激活（应退出程序）。"""
    lic = load_license()
    if lic is not None:
        return lic
    from ui.license_dialog import activate_dialog

    return activate_dialog()
