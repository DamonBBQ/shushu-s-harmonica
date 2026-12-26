import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import guard
from tools.license_tool import default_private_key


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.private = default_private_key()
        self.has_private = self.private.is_file()

    def _fixture(self, root: Path) -> None:
        (root / '_internal').mkdir(parents=True)
        (root / 'HarmonicaPlayer.exe').write_bytes(b'exe fixture')
        (root / '_internal' / 'base_library.zip').write_bytes(b'base fixture')
        (root / '_internal' / 'python312.dll').write_bytes(b'dll fixture')
        (root / '_internal' / 'VCRUNTIME140.dll').write_bytes(b'vc fixture')

    def test_non_frozen_startup_gate_is_open(self):
        self.assertEqual(guard.startup_gate(), '')

    def test_anti_debug_rejects_python_trace_env(self):
        with mock.patch.dict(os.environ, {'PYTHONINSPECT': '1'}):
            ok, reason = guard.anti_debug_check(strict=True)
            self.assertFalse(ok)
            self.assertIn('调试', reason)
        ok, _ = guard.anti_debug_check(strict=False)
        self.assertTrue(ok)

    def test_anti_debug_rejects_active_trace(self):
        with mock.patch.object(guard.sys, 'gettrace', return_value=lambda *a: None):
            ok, _ = guard.anti_debug_check(strict=True)
            self.assertFalse(ok)

    def test_missing_manifest_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._fixture(root)
            ok, reason = guard.verify_integrity(root)
            self.assertFalse(ok)
            self.assertIn('完整性清单', reason)

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_signed_manifest_verifies_and_detects_tampering(self):
        self.assertTrue(self.has_private)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._fixture(root)
            manifest = guard.write_integrity_manifest(root, private_file=self.private)
            self.assertIsNotNone(manifest)
            ok, reason = guard.verify_integrity(root)
            self.assertTrue(ok, reason)

            # 篡改 EXE：哈希不匹配
            exe = root / 'HarmonicaPlayer.exe'
            exe.write_bytes(b'exe tampered')
            ok, reason = guard.verify_integrity(root)
            self.assertFalse(ok)
            self.assertIn('被修改', reason)
            exe.write_bytes(b'exe fixture')

            # 篡改运行库：哈希不匹配
            dll = root / '_internal' / 'python312.dll'
            dll.write_bytes(b'dll tampered')
            ok, _ = guard.verify_integrity(root)
            self.assertFalse(ok)
            dll.write_bytes(b'dll fixture')

            # 伪造清单：修改 payload 但不重签，验签失败
            data = json.loads(manifest.read_text(encoding='ascii'))
            payload = json.loads(guard._b64url_decode(data['payload']))
            payload['files']['HarmonicaPlayer.exe'] = '0' * 64
            forged = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('utf-8')
            manifest.write_text(json.dumps({'payload': guard._b64url(forged), 'sig': data['sig']}), encoding='ascii')
            ok, reason = guard.verify_integrity(root)
            self.assertFalse(ok)
            self.assertIn('清单校验失败', reason)

            # 删除清单：直接拒绝
            manifest.unlink()
            ok, _ = guard.verify_integrity(root)
            self.assertFalse(ok)

    def test_incomplete_fixture_skips_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / '_internal').mkdir()
            (root / 'HarmonicaPlayer.exe').write_bytes(b'exe')
            (root / '_internal' / 'runtime.dll').write_bytes(b'rt')
            self.assertIsNone(guard.write_integrity_manifest(root))


if __name__ == '__main__':
    unittest.main()
