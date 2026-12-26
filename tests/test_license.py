import json
import os
import re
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
        segments = code.split('.')
        segments[1] = ('A' if segments[1][0] != 'A' else 'B') + segments[1][1:]
        tampered = '.'.join(segments)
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

    def _card(self, expires='2027-12-31', batch='测试批次'):
        return lic.make_card(
            {'v': 2, 'k': lic.new_card_key(), 'e': expires, 'b': batch},
            self.private,
        )

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_card_auto_binds_to_first_machine_and_rejects_transfer(self):
        card = self._card()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(lic, '_storage_dir', return_value=Path(tmp)), \
                    mock.patch.object(lic, 'ONLINE_REQUIRED', False):
                self.assertIsNone(lic.load_license(machine=self.machine_a))
                saved = lic.save_license(card, machine=self.machine_a)
                self.assertEqual(saved.source, '通用卡密')
                self.assertEqual(saved.machine, self.machine_a)
                loaded = lic.load_license(machine=self.machine_a)
                self.assertEqual(loaded.expires, '2027-12-31')
                # 转发到另一台电脑：绑定机器码不同，拒绝
                self.assertIsNone(lic.load_license(machine=self.machine_b))
                # 本地授权文件为 DPAPI 密文，不含卡密明文
                path = Path(tmp) / 'license.key'
                sealed = path.read_text(encoding='ascii')
                self.assertTrue(sealed.startswith('DHP1.'))
                self.assertNotIn(card, sealed)
                # 篡改密文（修改密文主体）：拒绝
                mid = len(sealed) // 2
                tampered = sealed[:mid] + ('A' if sealed[mid] != 'A' else 'B') + sealed[mid + 1:]
                path.write_text(tampered, encoding='ascii')
                self.assertIsNone(lic.load_license(machine=self.machine_a))

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_card_tampered_and_expired_rejected(self):
        card = self._card()
        segments = card.split('.')
        segments[1] = ('A' if segments[1][0] != 'A' else 'B') + segments[1][1:]
        tampered = '.'.join(segments)
        with self.assertRaises(lic.LicenseError):
            lic.verify_card(tampered, today=date(2027, 1, 1))
        expired = self._card(expires='2027-01-01')
        with self.assertRaises(lic.LicenseError):
            lic.verify_card(expired, today=date(2027, 1, 2))

    def test_card_key_unique(self):
        keys = {lic.new_card_key() for _ in range(50)}
        self.assertEqual(len(keys), 50)
        self.assertTrue(all(re.fullmatch(r'[A-HJ-NP-Z2-9]{12}', k) for k in keys))

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_online_activation_saves_issued_code_and_blocks_offline_card(self):
        from core import online_license as ol
        real_machine = lic.get_machine_code()
        card = self._card()
        issued = self._issue(real_machine)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(lic, '_storage_dir', return_value=Path(tmp)), \
                mock.patch.object(lic, 'ONLINE_REQUIRED', True), \
                mock.patch.object(ol, 'ONLINE_REQUIRED', True):
            with mock.patch.object(ol, '_post', return_value={'ok': True, 'code': issued}) as post:
                result = ol.activate_online(card, machine=real_machine)
                self.assertEqual(result.machine, real_machine)
                self.assertEqual(result.serial, 'SN001')
                self.assertEqual(post.call_args[0][1]['card'], card)
                self.assertEqual(post.call_args[0][1]['machine'], real_machine)
            self.assertEqual(lic.load_license(machine=real_machine).serial, 'SN001')
            with self.assertRaises(lic.LicenseError):
                lic.save_license(card, machine=real_machine)
            with mock.patch.object(ol, '_post', return_value={'valid': True}):
                ok, _ = ol.check_on_startup()
                self.assertTrue(ok)

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_startup_check_revoked_clears_license(self):
        from core import online_license as ol
        real_machine = lic.get_machine_code()
        issued = self._issue(real_machine)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(lic, '_storage_dir', return_value=Path(tmp)), \
                mock.patch.object(ol, 'ONLINE_REQUIRED', True):
            lic.save_license(issued, machine=real_machine)
            with mock.patch.object(ol, '_post', return_value={'valid': False, 'reason': '授权已被吊销'}):
                ok, reason = ol.check_on_startup()
                self.assertFalse(ok)
                self.assertIn('吊销', reason)
                self.assertIsNone(lic.load_license(machine=real_machine))

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_legacy_plaintext_license_still_loads(self):
        card = self._card()
        with tempfile.TemporaryDirectory() as tmp:
            binding = '\n'.join((card, self.machine_a, lic._card_binding_digest(card, self.machine_a))) + '\n'
            (Path(tmp) / 'license.key').write_text(binding, encoding='ascii')
            with mock.patch.object(lic, '_storage_dir', return_value=Path(tmp)), \
                    mock.patch.object(lic, 'ONLINE_REQUIRED', False):
                loaded = lic.load_license(machine=self.machine_a)
                self.assertIsNotNone(loaded)
                self.assertEqual(loaded.source, '通用卡密')

    def test_rollback_detected_from_secondary_marker(self):
        from datetime import timedelta
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp)
            secondary = store / 'secondary-seen.txt'
            secondary.write_text((date.today() + timedelta(days=5)).isoformat() + '\n', encoding='ascii')
            with mock.patch.object(lic, '_storage_dir', return_value=store), \
                    mock.patch.object(lic, '_secondary_markers_enabled', return_value=True), \
                    mock.patch.object(lic, '_secondary_seen_file', return_value=secondary):
                with self.assertRaises(lic.LicenseError):
                    lic._check_clock_rollback(date.today())

    def test_sealed_marker_does_not_expose_plaintext(self):
        sealed = lic._seal_marker('2027-01-01')
        self.assertTrue(sealed.startswith('DHM1.'))
        self.assertNotIn('2027-01-01', sealed)

    def test_client_signature_hmac(self):
        from core import online_license as ol
        sig = ol.client_signature(b'{"card":"x"}')
        self.assertEqual(len(sig), 64)
        self.assertNotEqual(sig, ol.client_signature(b'{"card":"y"}'))

    def test_updates_disabled_in_frozen_commercial_build(self):
        import importlib
        self.assertTrue(lic.COMMERCIAL_EDITION)
        with mock.patch.object(lic.sys, 'frozen', True, create=True):
            importlib.reload(lic)
            self.assertFalse(lic.UPDATES_ENABLED)
        importlib.reload(lic)


if __name__ == '__main__':
    unittest.main()
