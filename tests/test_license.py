import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from core import license as lic
from tools.license_tool import default_private_key


class LicenseTests(unittest.TestCase):
    def setUp(self):
        self.parts_a = ['MACHINE-GUID-AAAA', 'BOARD-UUID-AAAA', 'CPU-AAAA']
        self.parts_b = ['MACHINE-GUID-BBBB', 'BOARD-UUID-BBBB', 'CPU-BBBB']
        self.machine_a = lic.get_machine_code(self.parts_a)
        self.machine_b = lic.get_machine_code(self.parts_b)
        self.private = default_private_key()
        self.has_private = self.private.is_file()

    def _issue(self, machine, expires='2027-12-31', buyer='测试买家', serial='SN001', private=None):
        return lic.make_code(
            {'v': 1, 'm': machine, 'e': expires, 'b': buyer, 's': serial},
            private or self.private,
        )

    def test_machine_code_stable_and_unique(self):
        self.assertRegex(self.machine_a, lic.MACHINE_RE)
        self.assertEqual(self.machine_a, lic.get_machine_code(list(reversed(self.parts_a))))
        self.assertNotEqual(self.machine_a, self.machine_b)

    def test_machine_code_requires_hardware(self):
        with self.assertRaises(lic.LicenseError):
            lic.get_machine_code([])

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_valid_code(self):
        code = self._issue(self.machine_a)
        result = lic.verify_code(code, machine=self.machine_a, today=date(2027, 1, 1))
        self.assertEqual(result.machine, self.machine_a)
        self.assertEqual(result.buyer, '测试买家')
        self.assertEqual(result.serial, 'SN001')

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_code_rejected_on_other_machine(self):
        code = self._issue(self.machine_a)
        with self.assertRaises(lic.LicenseError):
            lic.verify_code(code, machine=self.machine_b, today=date(2027, 1, 1))

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_tampered_code_rejected(self):
        code = self._issue(self.machine_a)
        tampered = code[:-1] + ('A' if code[-1] != 'A' else 'B')
        with self.assertRaises(lic.LicenseError):
            lic.verify_code(tampered, machine=self.machine_a, today=date(2027, 1, 1))
        with self.assertRaises(lic.LicenseError):
            lic.verify_code('DH1.eyJ2IjoxfQ.AAAA', machine=self.machine_a)

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_expired_code_rejected(self):
        code = self._issue(self.machine_a, expires='2027-01-01')
        with self.assertRaises(lic.LicenseError):
            lic.verify_code(code, machine=self.machine_a, today=date(2027, 1, 2))
        result = lic.verify_code(code, machine=self.machine_a, today=date(2027, 1, 1))
        self.assertEqual(result.expires, '2027-01-01')

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_permanent_code(self):
        code = self._issue(self.machine_a, expires='永久')
        result = lic.verify_code(code, machine=self.machine_a, today=date(2099, 1, 1))
        self.assertEqual(result.expires, '永久')

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_foreign_private_key_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 生成另一个 2048 位 RSA 密钥以模拟盗版签发
            import subprocess
            cmd = [
                'powershell', '-NoProfile', '-NonInteractive', '-Command',
                '$r=[System.Security.Cryptography.RSA]::Create(2048);'
                '$p=$r.ExportParameters($true);'
                '[ordered]@{n=[BitConverter]::ToString($p.Modulus).Replace("-","").ToLower();'
                'd=[BitConverter]::ToString($p.D).Replace("-","").ToLower()} | ConvertTo-Json',
            ]
            fake = json.loads(subprocess.check_output(cmd, creationflags=lic._NO_WINDOW).decode('utf-8-sig'))
            key_file = Path(tmp) / 'fake.json'
            key_file.write_text(json.dumps(fake), encoding='utf-8')
            code = self._issue(self.machine_a, private=key_file)
            with self.assertRaises(lic.LicenseError):
                lic.verify_code(code, machine=self.machine_a, today=date(2027, 1, 1))

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_save_and_load(self):
        code = self._issue(self.machine_a)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(lic, '_storage_dir', return_value=Path(tmp)):
                self.assertIsNone(lic.load_license(machine=self.machine_a))
                saved = lic.save_license(code, machine=self.machine_a)
                self.assertEqual(saved.machine, self.machine_a)
                loaded = lic.load_license(machine=self.machine_a)
                self.assertEqual(loaded.serial, 'SN001')
                self.assertIsNone(lic.load_license(machine=self.machine_b))

    def test_updates_disabled_in_frozen_commercial_build(self):
        import importlib
        self.assertTrue(lic.COMMERCIAL_EDITION)
        with mock.patch.object(lic.sys, 'frozen', True, create=True):
            importlib.reload(lic)
            self.assertFalse(lic.UPDATES_ENABLED)
        importlib.reload(lic)


if __name__ == '__main__':
    unittest.main()
