"""商业版运行时防护：防篡改自检、防调试、启动后持续校验。

分层思路：
1. 防反编译/防修改：打包时用卖家私钥对 EXE 与关键运行库做 RSA-SHA256 签名清单
   （`_internal/integrity.json`），客户端运行时先验签再逐文件核对 SHA-256；
   私钥只存在于卖家机器，买家修改 EXE/DLL 后无法重新生成合法清单。
2. 防调试：检测 Windows 调试器与 Python 跟踪/调试环境变量。
3. 持续校验：窗口启动后定时复检授权与程序完整性，并后台周期性向激活服务器复核，
   避免“启动时通过→运行中被改文件/吊销”绕过。
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

from core.license_keys import PUBLIC_KEY_E, PUBLIC_KEY_N

MANIFEST_NAME = 'integrity.json'
_MANIFEST_LABEL = 'DHI1'
ONLINE_RECHECK_SECONDS = int(os.environ.get('DH_ONLINE_RECHECK', '600') or '600')
LOCAL_CHECK_MS = 30_000

# 需要写入防篡改清单的关键运行文件（相对程序根目录）
_MANIFEST_PATTERNS = (
    'HarmonicaPlayer.exe',
    '_internal/python3*.dll',
    '_internal/base_library.zip',
    '_internal/VCRUNTIME140*.dll',
)


def app_root() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_files(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for pattern in _MANIFEST_PATTERNS:
        for path in sorted(root.glob(pattern)):
            if path.is_file():
                files[path.relative_to(root).as_posix()] = _sha256_file(path)
    return files


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _b64url_decode(text: str) -> bytes:
    if not isinstance(text, str) or not text or any(c not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_' for c in text):
        raise ValueError('编码无效')
    raw = base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))
    if _b64url(raw) != text:
        raise ValueError('编码无效')
    return raw


def _rsa_verify(plain: bytes, signature: bytes) -> bool:
    public_n = int(PUBLIC_KEY_N, 16)
    public_e = int(PUBLIC_KEY_E, 16)
    size = (public_n.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    value = int.from_bytes(signature, 'big')
    if value >= public_n:
        return False
    em = pow(value, public_e, public_n).to_bytes(size, 'big')
    digest_info = bytes.fromhex('3031300d060960864801650304020105000420') + hashlib.sha256(plain).digest()
    expected = b'\x00\x01' + b'\xff' * (size - len(digest_info) - 3) + b'\x00' + digest_info
    return em == expected


def write_integrity_manifest(root: Path, private_file: str | Path | None = None) -> Path | None:
    """打包阶段调用：生成并签名防篡改清单；非完整打包目录（测试夹具）返回 None。"""
    root = Path(root)
    files = _manifest_files(root)
    runtime_markers = [name for name in files if name.startswith('_internal/')]
    if 'HarmonicaPlayer.exe' not in files or not runtime_markers:
        return None
    if private_file is None:
        private_file = os.environ.get('DH_PRIVATE_KEY') or str(
            Path.home() / '.delta-harmonica-seller' / 'private_key.json')
    private_path = Path(private_file)
    if not private_path.is_file():
        raise FileNotFoundError(
            f'缺少卖家私钥 {private_path}，无法生成防篡改清单（商业版打包必须使用卖家机器）')
    from core.license import _rsa_sign

    key = json.loads(private_path.read_text(encoding='utf-8-sig'))
    payload = json.dumps({'v': 1, 'files': files}, separators=(',', ':'), sort_keys=True).encode('utf-8')
    signature = _rsa_sign(payload, int(key['n'], 16), int(key['d'], 16))
    manifest = root / '_internal' / MANIFEST_NAME
    manifest.write_text(
        json.dumps({'payload': _b64url(payload), 'sig': _b64url(signature)}),
        encoding='ascii',
    )
    return manifest


def verify_integrity(root: Path | None = None) -> tuple[bool, str]:
    """验签并核对程序关键文件；任何缺失、篡改或清单伪造都会失败。"""
    root = Path(root) if root is not None else app_root()
    manifest = root / '_internal' / MANIFEST_NAME
    if not manifest.is_file():
        return False, '缺少程序完整性清单，请从官方渠道重新获取安装包'
    try:
        data = json.loads(manifest.read_text(encoding='utf-8'))
        payload = _b64url_decode(data['payload'])
        signature = _b64url_decode(data['sig'])
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return False, '程序完整性清单已损坏，请从官方渠道重新获取安装包'
    if not _rsa_verify(payload, signature):
        return False, '程序完整性清单校验失败，请从官方渠道重新获取安装包'
    try:
        info = json.loads(payload.decode('utf-8'))
        files = info.get('files') or {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False, '程序完整性清单内容无效'
    if not isinstance(files, dict) or 'HarmonicaPlayer.exe' not in files:
        return False, '程序完整性清单内容无效'
    for relative, expected in files.items():
        if not isinstance(relative, str) or '..' in relative or Path(relative).is_absolute():
            return False, '程序完整性清单内容无效'
        target = root / relative
        if not target.is_file():
            return False, '程序文件缺失，请重新下载官方版本'
        if _sha256_file(target) != expected:
            return False, '程序文件被修改，无法通过完整性校验，请重新下载官方版本'
    return True, ''


def anti_debug_check(strict: bool | None = None) -> tuple[bool, str]:
    """检测常见调试/跟踪环境；源码运行时默认不启用，避免影响开发与测试。"""
    if strict is None:
        strict = bool(getattr(sys, 'frozen', False))
    if not strict:
        return True, ''
    if sys.gettrace() is not None:
        return False, '检测到调试跟踪环境，程序无法启动'
    for name in ('PYTHONINSPECT', 'PYTHONSTARTUP', 'PYTHONBREAKPOINT'):
        if os.environ.get(name):
            return False, '检测到调试环境变量，程序无法启动'
    if os.name == 'nt':
        try:
            kernel32 = ctypes.windll.kernel32
            if kernel32.IsDebuggerPresent():
                return False, '检测到调试器，程序无法启动'
            present = ctypes.c_int(0)
            if kernel32.CheckRemoteDebuggerPresent(kernel32.GetCurrentProcess(), ctypes.byref(present)) and present.value:
                return False, '检测到调试器，程序无法启动'
        except Exception:
            pass
    return True, ''


def startup_gate() -> str:
    """启动入口校验：返回空串表示通过，否则返回阻止启动的原因。"""
    if not getattr(sys, 'frozen', False):
        return ''
    ok, reason = anti_debug_check(True)
    if not ok:
        return reason
    ok, reason = verify_integrity()
    if not ok:
        return reason
    return ''


def _start_online_worker(state: dict) -> None:
    from core.online_license import check_on_startup

    def loop() -> None:
        while not state['stop'].wait(ONLINE_RECHECK_SECONDS):
            try:
                ok, reason = check_on_startup(timeout=5)
            except Exception:
                ok, reason = True, ''
            if not ok:
                with state['lock']:
                    state['error'] = reason or '授权已失效，请重新激活'
                return

    threading.Thread(target=loop, name='dh-license-guard', daemon=True).start()


def start_guard(app, window=None) -> None:
    """窗口启动后开启持续防护：定时复检完整性/授权/调试器，并周期性在线复核。"""
    if not getattr(sys, 'frozen', False):
        return
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMessageBox

    from core.license import load_license

    state = {
        'error': '',
        'lock': threading.Lock(),
        'stop': threading.Event(),
        'busy': False,
        'done': False,
    }
    _start_online_worker(state)

    def fail(message: str) -> None:
        if state['done']:
            return
        state['done'] = True
        timer.stop()
        state['stop'].set()
        QMessageBox.critical(window, '授权校验失败', message)
        app.quit()

    def tick() -> None:
        if state['done'] or state['busy']:
            return
        with state['lock']:
            pending = state['error']
        if pending:
            fail(pending)
            return
        state['busy'] = True
        try:
            ok, reason = anti_debug_check(True)
            if ok:
                ok, reason = verify_integrity()
            if ok and load_license() is None:
                ok, reason = False, '授权已失效，请重新激活'
        finally:
            state['busy'] = False
        if not ok:
            fail(reason)

    timer = QTimer(app)
    timer.setInterval(LOCAL_CHECK_MS)
    timer.timeout.connect(tick)
    timer.start()
