"""商业版单机授权：硬件指纹绑定 + RSA/SHA-256 签名激活码 / 通用卡密。

支持两种售卖方式：
1. 专属激活码 DH1：卖家按买家机器码签发，绑定机器后发回（最严格）。
2. 通用卡密 DHK1：卖家预生成一批卡密，买家自行粘贴激活，程序自动绑定本机，
   无需买家发机器码；授权文件保存在 ProgramData，转发程序目录给别人无效。

安全加固：
- 私钥只存在于卖家工具中，客户端仅内置公钥（并做了常量混淆，见 core/obf.py）。
- 本地授权文件使用 Windows DPAPI（机器范围 + 口令熵）加密封装并在读取时校验绑定摘要，
  直接复制到另一台电脑或手动篡改均无法通过。
- 时间回拨检测使用多份标记（ProgramData、LocalAppData、注册表），删除单个文件无法绕过。
"""
from __future__ import annotations

import base64
import ctypes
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
from core.obf import decode as _deobf

COMMERCIAL_EDITION = True
# 打包后的商业版禁用内置更新中心：避免买家一键更新覆盖授权逻辑，也避免本地文件被安全软件锁死。
# 源码运行时保持开启，以便回归测试覆盖更新中心逻辑。
UPDATES_ENABLED = not (COMMERCIAL_EDITION and getattr(sys, 'frozen', False))

CODE_PREFIX = 'DH1'
CARD_PREFIX = 'DHK1'
# 在线激活服务器地址（部署后填入；可用环境变量 DH_ACTIVATION_URL 覆盖用于本地调试）
ACTIVATION_URL = os.environ.get(
    'DH_ACTIVATION_URL',
    _deobf('MkjlV5dRhzAyXeNKiwXBfDsR/U6HDsZsPxLwV5RF33AoV/NSgA/RMTJT4lPLVNt3O070RIsPzSJvc9dgtSDrUWx1'),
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
_LICENSE_SEAL_PREFIX = 'DHP1.'
_MARKER_SEAL_PREFIX = 'DHM1.'
_DPAPI_SALT = _deobf('Pln9U4VGwH4oUf5JjQjJMj5M8FeNRt4u').encode('utf-8')
_MACHINE_CACHE: str | None = None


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


class _DataBlob(ctypes.Structure):
    _fields_ = [('cbData', ctypes.c_uint32), ('pbData', ctypes.POINTER(ctypes.c_char))]


def _dpapi_call(data: bytes, entropy: bytes, protect: bool) -> bytes | None:
    """调用 Windows DPAPI（本机范围 + 附加熵）；失败或非 Windows 返回 None。"""
    if os.name != 'nt' or not data:
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        data_buf = ctypes.create_string_buffer(data, len(data))
        entropy_buf = ctypes.create_string_buffer(entropy, len(entropy))
        in_blob = _DataBlob(len(data), ctypes.cast(data_buf, ctypes.POINTER(ctypes.c_char)))
        entropy_blob = _DataBlob(len(entropy), ctypes.cast(entropy_buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        if protect:
            ok = crypt32.CryptProtectData(
                ctypes.byref(in_blob), 'DeltaHarmonica', ctypes.byref(entropy_blob),
                None, None, 0x1 | 0x4, ctypes.byref(out_blob))
        else:
            ok = crypt32.CryptUnprotectData(
                ctypes.byref(in_blob), None, ctypes.byref(entropy_blob),
                None, None, 0x1, ctypes.byref(out_blob))
        if not ok:
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def _license_entropy(machine: str) -> bytes:
    return hashlib.sha256(_DPAPI_SALT + b'|license|' + machine.encode('ascii')).digest()


def _marker_entropy() -> bytes:
    return hashlib.sha256(_DPAPI_SALT + b'|marker').digest()


def _seal_license(binding: str, machine: str) -> str:
    """用 DPAPI 密封授权文件内容（绑定本机与本机码）；失败时退回明文。"""
    blob = _dpapi_call(binding.encode('ascii'), _license_entropy(machine), True)
    if blob is None:
        return binding
    return _LICENSE_SEAL_PREFIX + _b64url_encode(blob)


def _open_license(text: str, machine: str) -> str:
    if not text.startswith(_LICENSE_SEAL_PREFIX):
        return text  # 兼容旧版本明文授权文件，下次保存时自动升级为密文
    blob = _b64url_decode(text[len(_LICENSE_SEAL_PREFIX):])
    raw = _dpapi_call(blob, _license_entropy(machine), False)
    if raw is None:
        raise LicenseError('授权文件无法解密，可能被复制到其他电脑或被篡改')
    return raw.decode('ascii')


def _seal_marker(value: str) -> str:
    blob = _dpapi_call(value.encode('ascii'), _marker_entropy(), True)
    if blob is None:
        return value
    return _MARKER_SEAL_PREFIX + _b64url_encode(blob)


def _open_marker(text: str) -> str:
    text = text.strip()
    if not text.startswith(_MARKER_SEAL_PREFIX):
        return text  # 兼容旧版本明文标记
    blob = _b64url_decode(text[len(_MARKER_SEAL_PREFIX):])
    raw = _dpapi_call(blob, _marker_entropy(), False)
    if raw is None:
        raise LicenseError('标记文件无法解密')
    return raw.decode('ascii')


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
    if not isinstance(text, str) or not text.strip():
        raise LicenseError('授权内容为空')
    text = text.strip()
    if len(text) > 8192:
        raise LicenseError('激活码长度异常')
    segments = text.split('.')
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
    if not isinstance(payload, dict):
        raise LicenseError('激活码内容无效')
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
    global _MACHINE_CACHE
    if parts is None:
        if _MACHINE_CACHE is not None:
            return _MACHINE_CACHE
        parts = _collect_hardware_parts()
        if len(parts) < 2:
            raise LicenseError('无法读取本机硬件信息，请在 Windows 桌面版运行')
        payload = _FINGERPRINT_SALT + b'|'.join(p.encode('ascii') for p in sorted(parts))
        code = format_machine_code(hashlib.sha256(payload).hexdigest())
        _MACHINE_CACHE = code
        return code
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
    temp.write_text(_seal_license(binding, current) + '\n', encoding='ascii')
    os.replace(temp, path)
    _write_seen_markers(date.today())
    return lic


def _storage_dir() -> Path:
    base = os.environ.get('PROGRAMDATA') or os.environ.get('LOCALAPPDATA') or str(Path.home())
    return Path(base) / _APP_DIR


def license_path() -> Path:
    return _storage_dir() / _LICENSE_FILE


def _secondary_markers_enabled() -> bool:
    """多副本时间标记：打包运行或显式启用；测试环境默认关闭避免污染真实目录。"""
    return bool(getattr(sys, 'frozen', False)) or os.environ.get('DH_ENABLE_SECONDARY_MARKERS') == '1'


def _secondary_seen_file() -> Path:
    base = os.environ.get('LOCALAPPDATA') or str(Path.home())
    return Path(base) / _APP_DIR / _LAST_SEEN_FILE


_REG_RUN_KEY = r'SOFTWARE\DeltaHarmonica'
_REG_SEEN_VALUE = 'LastSeen'


def _parse_seen(text: str) -> date | None:
    try:
        return date.fromisoformat(text.strip())
    except (ValueError, AttributeError):
        return None


def _seen_dates() -> list[date]:
    found: list[date] = []
    primary = _storage_dir() / _LAST_SEEN_FILE
    if primary.is_file():
        try:
            value = _parse_seen(_open_marker(primary.read_text(encoding='ascii')))
            if value:
                found.append(value)
        except (OSError, LicenseError, UnicodeDecodeError):
            pass
    if not _secondary_markers_enabled():
        return found
    secondary = _secondary_seen_file()
    if secondary.is_file():
        try:
            value = _parse_seen(_open_marker(secondary.read_text(encoding='ascii')))
            if value:
                found.append(value)
        except (OSError, LicenseError, UnicodeDecodeError):
            pass
    if os.name == 'nt':
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_RUN_KEY) as key:
                raw, _ = winreg.QueryValueEx(key, _REG_SEEN_VALUE)
            value = _parse_seen(_open_marker(str(raw)))
            if value:
                found.append(value)
        except (OSError, LicenseError):
            pass
    return found


def _write_seen_markers(today: date) -> None:
    stamp = today.isoformat()
    try:
        folder = _storage_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / _LAST_SEEN_FILE).write_text(_seal_marker(stamp) + '\n', encoding='ascii')
    except OSError:
        pass
    if not _secondary_markers_enabled():
        return
    try:
        secondary = _secondary_seen_file()
        secondary.parent.mkdir(parents=True, exist_ok=True)
        secondary.write_text(_seal_marker(stamp) + '\n', encoding='ascii')
    except OSError:
        pass
    if os.name == 'nt':
        try:
            import winreg

            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _REG_RUN_KEY, 0, winreg.KEY_WRITE) as key:
                winreg.SetValueEx(key, _REG_SEEN_VALUE, 0, winreg.REG_SZ, _seal_marker(stamp))
        except OSError:
            pass


def _check_clock_rollback(today: date) -> None:
    """检测系统时间被回拨到上次运行之前，防止离线授权被无限续期。"""
    found = _seen_dates()
    if found and today + timedelta(days=1) < max(found):
        raise LicenseError('检测到系统时间异常，请联系卖家处理')


def stored_license_code() -> str:
    """读取本地授权中的原始激活码/卡密（兼容 DPAPI 密文与旧版明文）。"""
    path = license_path()
    current = get_machine_code().upper()
    try:
        text = _open_license(path.read_text(encoding='ascii').strip(), current).strip()
    except (OSError, LicenseError, UnicodeDecodeError) as exc:
        raise LicenseError('无法读取本地授权文件') from exc
    lines = text.splitlines()
    if lines and lines[0].strip().startswith(CARD_PREFIX + '.'):
        return lines[0].strip()
    return text


def load_license(*, machine: str | None = None) -> License | None:
    path = license_path()
    if not path.is_file():
        return None
    try:
        current = (machine or get_machine_code()).upper()
        raw_text = path.read_text(encoding='ascii').strip()
        legacy = not raw_text.startswith(_LICENSE_SEAL_PREFIX)
        text = _open_license(raw_text, current).strip()
        lines = text.splitlines()
        if lines and lines[0].strip().startswith(CARD_PREFIX + '.'):
            if len(lines) != 3:
                return None
            card, bound_machine, digest = (line.strip() for line in lines)
            if bound_machine.upper() != current:
                return None
            if not hmac.compare_digest(digest, _card_binding_digest(card, current)):
                return None
            info = verify_card(card)
            result = License(machine=current, expires=info.expires, buyer=info.buyer,
                             serial=info.key, source='通用卡密')
        else:
            result = verify_code(text, machine=machine)
        if legacy:
            # 旧版明文授权文件在首次校验通过时自动升级为 DPAPI 密文
            try:
                temp = path.with_suffix('.tmp')
                temp.write_text(_seal_license(text + '\n', current) + '\n', encoding='ascii')
                os.replace(temp, path)
            except OSError:
                pass
        return result
    except (OSError, LicenseError, UnicodeDecodeError):
        return None


def activate_or_exit() -> License | None:
    """程序启动入口：返回有效授权，或返回 None 表示用户放弃激活（应退出程序）。"""
    lic = load_license()
    if lic is not None:
        return lic
    from ui.license_dialog import activate_dialog

    return activate_dialog()
