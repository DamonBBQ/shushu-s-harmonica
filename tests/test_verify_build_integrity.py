import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from core import guard
from tools import verify_build_integrity as vbi
from tools.license_tool import default_private_key


class VerifyBuildIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.private = default_private_key()
        self.has_private = self.private.is_file()

    @staticmethod
    def _fixture(root: Path) -> None:
        (root / '_internal').mkdir(parents=True)
        (root / 'HarmonicaPlayer.exe').write_bytes(b'exe fixture')
        (root / '_internal' / 'python312.dll').write_bytes(b'python fixture')
        (root / '_internal' / 'base_library.zip').write_bytes(b'stdlib fixture')
        (root / '_internal' / 'VCRUNTIME140.dll').write_bytes(b'vc fixture')

    @staticmethod
    def _make_zip(app: Path, archive: Path) -> None:
        with ZipFile(archive, 'w', compression=ZIP_DEFLATED) as bundle:
            for path in sorted(app.rglob('*')):
                if path.is_file():
                    bundle.write(path, path.relative_to(app.parent).as_posix())
        archive.with_suffix('.zip.sha256').write_text(
            hashlib.sha256(archive.read_bytes()).hexdigest() + '\n', encoding='ascii')

    def test_missing_directory_and_zip_report_problems(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertTrue(vbi.verify_directory(root / 'nope'))
            self.assertTrue(vbi.verify_zip(root / 'nope.zip'))
            self.assertEqual(vbi.main(['--zip', str(root / 'nope.zip')]), 1)

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_valid_dir_and_zip_pass(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dist = root / 'dist'
            dist.mkdir()
            app = dist / 'HarmonicaPlayer'
            self._fixture(app)
            guard.write_integrity_manifest(app, private_file=self.private)
            archive = dist / 'HarmonicaPlayer-2.1.0-windows-x64.zip'
            self._make_zip(app, archive)
            self.assertEqual(vbi.verify_directory(app), [])
            self.assertEqual(vbi.verify_zip(archive), [])
            self.assertEqual(vbi.main(['--zip', str(archive)]), 0)
            self.assertTrue(vbi.verify_build(root, version='2.1.0', extra_dirs=(app,)))

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_tampered_exe_detected_in_dir_and_zip(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = root / 'HarmonicaPlayer'
            self._fixture(app)
            guard.write_integrity_manifest(app, private_file=self.private)
            archive = root / 'HarmonicaPlayer-2.1.0-windows-x64.zip'
            self._make_zip(app, archive)

            (app / 'HarmonicaPlayer.exe').write_bytes(b'exe tampered')
            problems = vbi.verify_directory(app)
            self.assertTrue(problems)
            self.assertIn('被修改', ' '.join(problems))

            with ZipFile(archive, 'a', compression=ZIP_DEFLATED) as bundle:
                bundle.writestr('HarmonicaPlayer/HarmonicaPlayer.exe', b'exe tampered')
            problems = vbi.verify_zip(archive, check_checksum=False)
            self.assertTrue(problems)
            self.assertIn('哈希不符', ' '.join(problems))

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_missing_manifest_or_checksum_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = root / 'HarmonicaPlayer'
            self._fixture(app)
            manifest = guard.write_integrity_manifest(app, private_file=self.private)
            archive = root / 'HarmonicaPlayer-2.1.0-windows-x64.zip'
            self._make_zip(app, archive)

            manifest.unlink()
            self.assertTrue(vbi.verify_directory(app))
            (archive.with_suffix('.zip.sha256')).unlink()
            problems = vbi.verify_zip(archive)
            self.assertTrue(problems)
            self.assertIn('校验文件', ' '.join(problems))

    @unittest.skipUnless(os.environ.get('DH_RUN_LICENSE_TESTS') == '1', '卖家私钥未配置时跳过')
    def test_unsigned_or_partial_manifest_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = root / 'HarmonicaPlayer'
            self._fixture(app)
            manifest = guard.write_integrity_manifest(app, private_file=self.private)
            data = json.loads(manifest.read_text(encoding='ascii'))
            payload = json.loads(guard._b64url_decode(data['payload']))
            payload['files'].pop('_internal/VCRUNTIME140.dll')
            forged = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('utf-8')
            # 未重签 → 验签失败
            manifest.write_text(json.dumps({'payload': guard._b64url(forged), 'sig': data['sig']}), encoding='ascii')
            self.assertIn('校验失败', ' '.join(vbi.verify_directory(app)))

            # 由合法私钥重签，但漏签 DLL → 覆盖率检查失败
            guard.write_integrity_manifest(app, private_file=self.private)
            data = json.loads(manifest.read_text(encoding='ascii'))
            payload = json.loads(guard._b64url_decode(data['payload']))
            payload['files'].pop('_internal/VCRUNTIME140.dll')
            forged = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('utf-8')
            from core.license import _rsa_sign
            key = json.loads(self.private.read_text(encoding='utf-8-sig'))
            sig = _rsa_sign(forged, int(key['n'], 16), int(key['d'], 16))
            manifest.write_text(json.dumps({'payload': guard._b64url(forged), 'sig': guard._b64url(sig)}), encoding='ascii')
            self.assertIn('漏签', ' '.join(vbi.verify_directory(app)))


if __name__ == '__main__':
    unittest.main()
