import hashlib
import json
import os
import stat
import sys
import subprocess
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from core.app_updater import (
    ApplicationRelease,
    ApplicationUpdater,
    PreparedUpdate,
    UpdateError,
    _read_url,
    parse_version,
)
from core.update_http import UpdateCancelled
from core.app_updater import WINDOWS_ARCH
from core.version import __version__


class Response:
    def __init__(self, data, headers=None):
        self.data = data
        self.headers = headers or {}
        self.stream = BytesIO(data)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, size=-1):
        return self.stream.read(size)


class ApplicationUpdaterTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.updater = ApplicationUpdater()
        sleeper = patch('core.update_http.time.sleep')
        sleeper.start()
        self.addCleanup(sleeper.stop)

    @staticmethod
    def release(data=b'package', version='1.1.0'):
        return ApplicationRelease(
            version=version,
            tag=f'v{version}',
            asset_name=f'HarmonicaPlayer-{version}-windows-{WINDOWS_ARCH}.zip',
            download_url=(
                'https://api.github.com/repos/DamonBBQ/shushu-s-harmonica/'
                f'releases/assets/{1000 + int(version.split(".")[-1])}'),
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )

    @staticmethod
    def metadata(release):
        asset = release.asset_name
        asset_id = int(release.download_url.rsplit('/', 1)[-1])
        checksum_url = release.download_url.rsplit('/', 1)[0] + f'/{asset_id + 1}'
        return {
            'tag_name': release.tag,
            'draft': False,
            'prerelease': False,
            'assets': [
                {'name': asset, 'size': release.size, 'url': release.download_url,
                 'browser_download_url': (
                     'https://github.com/DamonBBQ/shushu-s-harmonica/releases/download/'
                     f'{release.tag}/{asset}')},
                {'name': f'{asset}.sha256', 'size': 65,
                 'url': checksum_url,
                 'browser_download_url': (
                     'https://github.com/DamonBBQ/shushu-s-harmonica/releases/download/'
                     f'{release.tag}/{asset}.sha256')},
            ],
        }

    def test_version_comparison_is_numeric(self):
        self.assertEqual(parse_version('v1.10.0'), (1, 10, 0))
        self.assertGreater(parse_version('1.10.0'), parse_version('1.9.9'))
        with self.assertRaises(UpdateError):
            parse_version('1.1-beta')

    def test_installed_version_prefers_valid_app_version_marker(self):
        install_dir = self.root / 'HarmonicaPlayer'
        install_dir.mkdir()
        marker = install_dir / 'app-version.txt'
        marker.write_text(' 1.5.5\n', encoding='utf-8')
        self.assertEqual(ApplicationUpdater.installed_version(install_dir), '1.5.5')
        (install_dir / 'app-version.txt').write_text('v1.5.5\n', encoding='utf-8')
        self.assertEqual(ApplicationUpdater.installed_version(install_dir), '1.5.5')

        marker.write_text('debug-build', encoding='utf-8')
        self.assertEqual(ApplicationUpdater.installed_version(install_dir), __version__)
        self.assertEqual(
            ApplicationUpdater.installed_version(self.root / 'missing'), __version__)

    def test_check_selects_versioned_package_and_checksum(self):
        release = self.release()
        with patch('core.app_updater._read_url', side_effect=(
                json.dumps(self.metadata(release)).encode('utf-8'),
                f'{release.sha256}  {release.asset_name}\n'.encode('ascii'))) as reader:
            self.assertEqual(self.updater.check_for_update('1.0.0'), release)
        self.assertEqual(reader.call_args_list[1].kwargs['accept'], 'application/octet-stream')

    def test_update_never_selects_a_different_architecture(self):
        release = self.release()
        other = 'x86' if WINDOWS_ARCH == 'x64' else 'x64'
        metadata = json.dumps(self.metadata(release)).replace('-windows-' + WINDOWS_ARCH, '-windows-' + other)
        with patch('core.app_updater._read_url', return_value=metadata.encode()) as reader:
            with self.assertRaisesRegex(UpdateError, '尚未就绪'):
                self.updater.check_for_update('1.0.0')
            self.assertEqual(reader.call_count, 1)

    def test_check_returns_none_without_a_release(self):
        error = HTTPError('https://github.com', 404, 'Not Found', {}, BytesIO())
        self.addCleanup(error.close)
        with patch('core.app_updater._read_url', side_effect=error):
            self.assertIsNone(self.updater.check_for_update())

    def test_check_returns_none_for_current_or_older_version(self):
        release = self.release()
        with patch('core.app_updater._read_url', return_value=json.dumps(self.metadata(release)).encode()):
            self.assertIsNone(self.updater.check_for_update('1.1.0'))
            self.assertIsNone(self.updater.check_for_update('2.0.0'))

    def test_check_reports_incomplete_release_when_windows_package_missing(self):
        with patch('core.app_updater._read_url', return_value=json.dumps({
                'tag_name': 'v1.1.0', 'draft': False, 'prerelease': False, 'assets': [],
        }).encode()):
            with self.assertRaisesRegex(UpdateError, '尚未就绪'):
                self.updater.check_for_update('1.0.0')

    def test_check_rejects_untrusted_download_host(self):
        release = self.release()
        metadata = self.metadata(release)
        metadata['assets'][0]['url'] = 'https://example.com/update.zip'
        with patch('core.app_updater._read_url', return_value=json.dumps(metadata).encode()):
            with self.assertRaisesRegex(UpdateError, '不安全'):
                self.updater.check_for_update('1.0.0')

    def test_check_rejects_untrusted_api_asset_path(self):
        release = self.release()
        metadata = self.metadata(release)
        metadata['assets'][0]['url'] = (
            'https://api.github.com/repos/another-owner/another-repo/releases/assets/123')
        with patch('core.app_updater._read_url', return_value=json.dumps(metadata).encode()):
            with self.assertRaisesRegex(UpdateError, '不安全'):
                self.updater.check_for_update('1.0.0')

    def test_check_requires_checksum_asset(self):
        release = self.release()
        metadata = self.metadata(release)
        metadata['assets'].pop()
        with patch('core.app_updater._read_url', return_value=json.dumps(metadata).encode()):
            with self.assertRaisesRegex(UpdateError, 'SHA-256'):
                self.updater.check_for_update('1.0.0')

    def test_download_verifies_size_and_sha256(self):
        data = b'verified package'
        release = self.release(data)
        destination = self.root / 'update.zip'
        progress = []
        with patch('core.app_updater.urlopen', return_value=Response(
                data, {'Content-Length': str(len(data))})) as opener:
            self.updater.download(release, destination, lambda *args: progress.append(args))
        self.assertEqual(opener.call_args.args[0].get_header('Accept'), 'application/octet-stream')
        self.assertEqual(destination.read_bytes(), data)
        self.assertEqual(progress, [(len(data), len(data), release.asset_name)])

    def test_download_rejects_checksum_mismatch(self):
        release = self.release(b'expected')
        with patch('core.app_updater.urlopen', side_effect=lambda *_args, **_kwargs: Response(b'tampered')):
            with self.assertRaisesRegex(UpdateError, 'SHA-256'):
                self.updater.download(release, self.root / 'update.zip')

    def test_metadata_read_retries_connection_reset(self):
        reset = URLError(ConnectionResetError('connection reset'))
        with patch('core.update_http.urlopen', side_effect=(reset, Response(b'ok'))) as opener:
            self.assertEqual(_read_url('https://github.com/metadata', 10), b'ok')
        self.assertEqual(opener.call_count, 2)

    def test_metadata_read_retries_truncated_responses(self):
        with patch('core.update_http.urlopen', side_effect=(
                Response(b'{', {'Content-Length': '2'}),
                Response(b'{}', {'Content-Length': '2'}))) as opener:
            self.assertEqual(_read_url('https://github.com/metadata', 10), b'{}')
        self.assertEqual(opener.call_count, 2)

    def test_download_retries_connection_reset(self):
        data = b'verified package'
        release = self.release(data)
        reset = URLError(ConnectionResetError('connection reset'))
        destination = self.root / 'update.zip'
        with patch('core.app_updater.urlopen', side_effect=(
                reset, Response(data, {'Content-Length': str(len(data))}))) as opener:
            self.assertEqual(self.updater.download(release, destination), destination)
        self.assertEqual(opener.call_count, 2)
        self.assertEqual(destination.read_bytes(), data)

    def test_download_retries_an_incomplete_response(self):
        data = b'verified package'
        release = self.release(data)
        destination = self.root / 'update.zip'
        with patch('core.app_updater.urlopen', side_effect=(
                Response(b'pkg', {'Content-Length': str(len(data))}),
                Response(data, {'Content-Length': str(len(data))}))) as opener:
            self.updater.download(release, destination)
        self.assertEqual(opener.call_count, 2)
        self.assertEqual(destination.read_bytes(), data)

    def test_failed_retries_keep_existing_destination_and_remove_partial_file(self):
        release = self.release(b'verified package')
        destination = self.root / 'update.zip'
        destination.write_bytes(b'previous package')
        with patch('core.app_updater.urlopen', return_value=Response(
                b'pkg', {'Content-Length': str(release.size)})) as opener:
            with self.assertRaisesRegex(UpdateError, '下载不完整'):
                self.updater.download(release, destination)
        self.assertEqual(opener.call_count, 3)
        self.assertEqual(destination.read_bytes(), b'previous package')
        self.assertFalse((self.root / '.update.zip.part').exists())

    def test_resume_range_uses_remaining_bytes_and_original_hash(self):
        data = b'resumable'
        release = self.release(data)
        second = Response(data[3:], {'Content-Range': 'bytes 3-8/9', 'Content-Length': '6'})
        second.status = 206
        with patch('core.app_updater.urlopen', side_effect=[Response(data[:3]), second]) as fetch:
            path = self.updater.download(release, self.root / 'new.zip')
        self.assertEqual(fetch.call_args.args[0].get_header('Range'), 'bytes=3-')
        self.assertEqual(path.read_bytes(), data)

    def test_wrong_resume_offset_never_commits(self):
        partial = Response(b'rest', {'Content-Range': 'bytes 0-3/9'})
        partial.status = 206
        with patch('core.app_updater.urlopen', side_effect=[Response(b'part'), partial]):
            with self.assertRaisesRegex(UpdateError, '续传范围'):
                self.updater.download(self.release(), self.root / 'new.zip')
        self.assertFalse(list(self.root.iterdir()))

    def test_cancelled_download_keeps_previous_zip_and_cleans_up(self):
        cancel = Event()
        updater = ApplicationUpdater(cancel=cancel)
        dest = self.root / 'app.zip'
        dest.write_bytes(b'original')
        with patch('core.app_updater.urlopen', return_value=Response(b'package')):
            with self.assertRaises(UpdateCancelled):
                updater.download(self.release(), dest, lambda *_: cancel.set())
        self.assertEqual(list(self.root.iterdir()), [dest])
        self.assertEqual(dest.read_bytes(), b'original')

    def test_reject_duplicate_asset_unfinished_asset_or_inconsistent_digest(self):
        release = self.release()
        for invalid in ('duplicate', 'pending', 'mismatch', 'wrong_name'):
            meta = self.metadata(release)
            checksum = release.sha256
            if invalid == 'duplicate':
                meta['assets'].append(meta['assets'][0])
            elif invalid == 'pending':
                meta['assets'][0]['state'] = 'starter'
            elif invalid == 'mismatch':
                meta['assets'][0]['digest'] = 'sha256:' + 'a' * 64
            else:
                checksum += '  wrong.zip'
            with self.subTest(invalid=invalid), patch('core.app_updater._read_url', side_effect=[
                    json.dumps(meta).encode(), checksum.encode()]):
                with self.assertRaises(UpdateError):
                    self.updater.check_for_update('1.0.0')

    def test_update_extraction_honors_cancellation_and_windows_paths(self):
        archive = self.root / 'pkg.zip'
        cancel = Event()
        cancel.set()
        for name in ('nul.mid', 'name. ', 'bad?.mid'):
            with zipfile.ZipFile(archive, 'w') as package:
                package.writestr('HarmonicaPlayer/scores/' + name, '1')
            with self.assertRaises(UpdateCancelled):
                self.updater._extract_package(archive, self.root / 'out', cancel)
            with self.assertRaisesRegex(UpdateError, '路径'):
                self.updater._extract_package(archive, self.root / 'out')

    def make_package(self):
        install_dir = self.root / 'HarmonicaPlayer'
        scores_dir = install_dir / 'scores'
        scores_dir.mkdir(parents=True)
        (install_dir / 'HarmonicaPlayer.exe').write_bytes(b'old executable')
        (scores_dir / '.git-scores.json').write_text(json.dumps({
            'version': 1, 'scores': ['built-in.txt'],
        }), encoding='utf-8')
        (scores_dir / 'built-in.txt').write_text('TITLE=old\nBPM=60\n1\n', encoding='utf-8')
        (scores_dir / 'custom.txt').write_text('TITLE=custom\nBPM=60\n2\n', encoding='utf-8')
        (scores_dir / 'new.txt').write_text('TITLE=local conflict\nBPM=60\n3\n', encoding='utf-8')
        (scores_dir / '.update-backups').mkdir()
        (scores_dir / '.update-backups/previous.txt').write_text('backup', encoding='utf-8')

        archive = BytesIO()
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as package:
            package.writestr('HarmonicaPlayer/HarmonicaPlayer.exe', b'new executable')
            package.writestr('HarmonicaPlayer/_internal/python312.dll', b'dependency')
            package.writestr('HarmonicaPlayer/app-version.txt', '1.1.0\n')
            package.writestr('HarmonicaPlayer/scores/.git-scores.json', json.dumps({
                'version': 1, 'scores': ['built-in.txt', 'new.txt'],
            }))
            package.writestr('HarmonicaPlayer/scores/built-in.txt', 'TITLE=new\nBPM=60\n4\n')
            package.writestr('HarmonicaPlayer/scores/new.txt', 'TITLE=remote\nBPM=60\n5\n')
        return install_dir, scores_dir, archive.getvalue()

    def test_prepare_replaces_managed_scores_and_preserves_local_files(self):
        install_dir, scores_dir, data = self.make_package()
        release = self.release(data)

        def download(_release, destination, progress):
            destination.write_bytes(data)
            if progress:
                progress(len(data), len(data), release.asset_name)

        with patch.object(self.updater, 'download', side_effect=download):
            prepared = self.updater.prepare_update(release, install_dir, scores_dir)
        self.addCleanup(prepared.cleanup)
        app_dir = prepared.staging_dir / 'payload' / 'HarmonicaPlayer'
        self.assertEqual((app_dir / 'HarmonicaPlayer.exe').read_bytes(), b'new executable')
        self.assertEqual((app_dir / '_internal/python312.dll').read_bytes(), b'dependency')
        self.assertIn('TITLE=new', (app_dir / 'scores/built-in.txt').read_text(encoding='utf-8'))
        self.assertFalse((app_dir / 'scores/custom.txt').exists())
        self.assertIn('TITLE=custom', (scores_dir / 'custom.txt').read_text(encoding='utf-8'))
        self.assertFalse((app_dir / 'scores/new.txt').exists())
        self.assertIn('TITLE=local conflict', (scores_dir / 'new.txt').read_text(encoding='utf-8'))
        self.assertEqual((scores_dir / '.update-backups/previous.txt').read_text(encoding='utf-8'), 'backup')
        manifest = json.loads((app_dir / 'scores/.git-scores.json').read_text(encoding='utf-8'))
        self.assertEqual(set(manifest['scores']), {'built-in.txt'})
        self.assertEqual((scores_dir / 'built-in.txt').read_text(encoding='utf-8'),
                         'TITLE=old\nBPM=60\n1\n')
        self.assertTrue(prepared.script_path.read_bytes().startswith(b'\xef\xbb\xbf'))
        config = json.loads(prepared.config_path.read_text(encoding='utf-8'))
        self.assertEqual(Path(config['install_dir']), install_dir.resolve())
        self.assertTrue(Path(config['backup_dir']).is_relative_to(install_dir.resolve().parent))
        expected = {'HarmonicaPlayer.exe', '_internal', 'app-version.txt',
                    'scores/.git-scores.json', 'scores/built-in.txt'}
        self.assertEqual(set(config['previous_paths']), expected)
        self.assertEqual(set(config['incoming_paths']), expected)

    def test_update_plan_only_replaces_owned_entries(self):
        install_dir, scores_dir, data = self.make_package()
        (scores_dir / 'new.txt').unlink()
        (scores_dir / 'old.txt').write_text('1 2 3', encoding='utf-8')
        (scores_dir / '.git-scores.json').write_text(json.dumps({
            'version': 1, 'scores': ['built-in.txt', 'old.txt'],
        }), encoding='utf-8')
        (install_dir / '个人导出.mid').write_bytes(b'export')
        with patch('core.app_updater.urlopen', return_value=Response(data)):
            prepared = self.updater.prepare_update(self.release(data), install_dir, scores_dir)
        self.addCleanup(prepared.cleanup)
        config = json.loads(prepared.config_path.read_text(encoding='utf-8'))
        old, new = set(config['previous_paths']), set(config['incoming_paths'])
        self.assertEqual(old - new, {'scores/old.txt'})
        self.assertEqual(new - old, {'scores/new.txt'})
        self.assertTrue({'个人导出.mid', 'scores/custom.txt', 'scores/.update-backups'}
                        .isdisjoint(old | new))
        self.assertEqual((install_dir / '个人导出.mid').read_bytes(), b'export')

    def exercise_update_helper(self, fail_restart, *, edit=False, early_exit=False):
        install_dir, scores_dir, data = self.make_package()
        (install_dir / '_internal').mkdir()
        (install_dir / '_internal/old.dll').write_bytes(b'old runtime')
        (install_dir / '个人导出.mid').write_bytes(b'export')
        with patch('core.app_updater.urlopen', return_value=Response(data)):
            prepared = self.updater.prepare_update(self.release(data), install_dir, scores_dir)
        self.addCleanup(prepared.cleanup)
        config = json.loads(prepared.config_path.read_text(encoding='utf-8'))
        config['process_id'] = 2147483647  # Do not wait for the test process.
        prepared.config_path.write_text(json.dumps(config), encoding='utf-8')
        # Run the real file transaction against a temporary directory only.
        # Stub process startup so the test never invokes a generated executable.
        stub = "throw 'restart failed'" if fail_restart else 'return'
        if edit:
            (scores_dir / 'built-in.txt').write_text('TITLE=edited\n2', encoding='utf-8')
        if early_exit:
            stub = '$obj = New-Object PSObject; $obj | Add-Member ScriptMethod WaitForExit { $true }; return $obj'
        script = prepared.script_path.read_text(encoding='utf-8-sig')
        prepared.script_path.write_text(
            'function Start-Process($FilePath, $WorkingDirectory) { ' + stub + ' }\n' + script,
            encoding='utf-8-sig')
        powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        result = subprocess.run(
            [str(powershell), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', str(prepared.script_path), str(prepared.config_path)],
            capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, int(fail_restart), result.stderr)
        self.assertEqual((install_dir / '个人导出.mid').read_bytes(), b'export')
        self.assertIn('TITLE=custom', (scores_dir / 'custom.txt').read_text(encoding='utf-8'))
        self.assertIn('TITLE=local conflict', (scores_dir / 'new.txt').read_text(encoding='utf-8'))
        self.assertEqual((scores_dir / '.update-backups/previous.txt').read_bytes(), b'backup')
        self.assertEqual((install_dir / 'HarmonicaPlayer.exe').read_bytes(),
                         b'old executable' if fail_restart else b'new executable')
        self.assertEqual((install_dir / '_internal/old.dll').exists(), fail_restart)
        self.assertEqual((install_dir / '_internal/python312.dll').exists(), not fail_restart)
        self.assertIn('TITLE=edited' if edit else 'TITLE=old' if fail_restart else 'TITLE=new',
                      (scores_dir / 'built-in.txt').read_text(encoding='utf-8'))
        self.assertEqual(Path(config['log_path']).exists(), fail_restart)
        if not fail_restart:
            backup, = (scores_dir / '.update-backups').glob('app-*/built-in.txt')
            self.assertIn('TITLE=old', backup.read_text(encoding='utf-8'))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows update helper only')
    def test_update_helper_preserves_files_beside_the_executable(self):
        self.exercise_update_helper(fail_restart=False)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows update helper only')
    def test_update_helper_restores_owned_files_if_restart_fails(self):
        self.exercise_update_helper(fail_restart=True)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows update helper only')
    def test_update_helper_aborts_on_late_user_edit(self):
        self.exercise_update_helper(fail_restart=True, edit=True)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows update helper only')
    def test_update_helper_rolls_back_early_exit(self):
        self.exercise_update_helper(fail_restart=True, early_exit=True)

    def test_prepare_preserves_case_variant_local_score(self):
        install_dir, scores_dir, data = self.make_package()
        (scores_dir / 'new.txt').unlink()
        (scores_dir / 'NEW.TXT').write_text('TITLE=local case variant\nBPM=60\n6\n', encoding='utf-8')
        release = self.release(data)

        def download(_release, destination, _progress):
            destination.write_bytes(data)

        with patch.object(self.updater, 'download', side_effect=download):
            prepared = self.updater.prepare_update(release, install_dir, scores_dir)
        self.addCleanup(prepared.cleanup)
        app_scores = prepared.staging_dir / 'payload' / 'HarmonicaPlayer' / 'scores'
        names = {path.name for path in app_scores.iterdir() if path.suffix.lower() == '.txt'}
        self.assertNotIn('NEW.TXT', names)
        self.assertNotIn('new.txt', names)
        self.assertIn('local case variant', (scores_dir / 'NEW.TXT').read_text(encoding='utf-8'))
        manifest = json.loads((app_scores / '.git-scores.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['scores'], ['built-in.txt'])

    def test_prepare_cleans_staging_when_local_manifest_is_corrupt(self):
        install_dir, scores_dir, data = self.make_package()
        (scores_dir / '.git-scores.json').write_text('{broken', encoding='utf-8')
        release = self.release(data)

        def download(_release, destination, _progress):
            destination.write_bytes(data)

        with patch.object(self.updater, 'download', side_effect=download):
            with self.assertRaisesRegex(UpdateError, '清单格式损坏'):
                self.updater.prepare_update(release, install_dir, scores_dir)
        self.assertEqual(list(install_dir.parent.glob('.HarmonicaPlayer-update-*')), [])

    def test_extract_rejects_path_traversal(self):
        archive = self.root / 'bad.zip'
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('HarmonicaPlayer/../escape.txt', b'bad')
        with self.assertRaisesRegex(UpdateError, '不安全'):
            self.updater._extract_package(archive, self.root / 'extracted')
        self.assertFalse((self.root / 'escape.txt').exists())

    def test_extract_rejects_symbolic_links(self):
        archive = self.root / 'link.zip'
        with zipfile.ZipFile(archive, 'w') as package:
            entry = zipfile.ZipInfo('HarmonicaPlayer/link')
            entry.create_system = 3
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            package.writestr(entry, b'../outside')
        with self.assertRaisesRegex(UpdateError, '符号链接'):
            self.updater._extract_package(archive, self.root / 'extracted')

    def test_extract_rejects_case_insensitive_duplicates(self):
        archive = self.root / 'duplicate.zip'
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('HarmonicaPlayer/File.txt', b'one')
            package.writestr('HarmonicaPlayer/file.txt', b'two')
        with self.assertRaisesRegex(UpdateError, '重复'):
            self.updater._extract_package(archive, self.root / 'extracted')

    def test_validate_requires_runtime_dependencies(self):
        app_dir = self.root / 'HarmonicaPlayer'
        app_dir.mkdir()
        (app_dir / 'HarmonicaPlayer.exe').write_bytes(b'exe')
        (app_dir / 'app-version.txt').write_text('1.1.0', encoding='utf-8')
        (app_dir / 'scores').mkdir()
        (app_dir / 'scores/.git-scores.json').write_text(
            '{"version": 1, "scores": []}', encoding='utf-8')
        with self.assertRaisesRegex(UpdateError, '运行依赖'):
            self.updater._validate_package(app_dir, '1.1.0')

    def test_validate_rejects_missing_manifest_or_bundled_score(self):
        app_dir = self.root / 'HarmonicaPlayer'
        (app_dir / '_internal').mkdir(parents=True)
        scores = app_dir / 'scores'
        scores.mkdir()
        (app_dir / 'HarmonicaPlayer.exe').write_bytes(b'exe')
        (app_dir / 'app-version.txt').write_text('1.1.0', encoding='utf-8')
        with self.assertRaisesRegex(UpdateError, 'Git 曲目清单'):
            self.updater._validate_package(app_dir, '1.1.0')

        (scores / '.git-scores.json').write_text(
            '{"version": 1, "scores": ["built-in.txt"]}', encoding='utf-8')
        with self.assertRaisesRegex(UpdateError, 'built-in.txt'):
            self.updater._validate_package(app_dir, '1.1.0')

    @unittest.skipUnless(sys.platform == 'win32', 'Windows update helper only')
    def test_prepared_update_launches_detached_powershell(self):
        script = self.root / 'apply-update.ps1'
        config = self.root / 'update.json'
        script.write_text('', encoding='utf-8')
        config.write_text('{}', encoding='utf-8')
        install_dir = self.root / 'HarmonicaPlayer'
        install_dir.mkdir()
        prepared = PreparedUpdate(self.root, install_dir, script, config)
        with patch('core.app_updater.subprocess.Popen') as popen:
            prepared.launch()
        command = popen.call_args.args[0]
        self.assertEqual(command[0], str(Path(os.environ['SystemRoot']) /
                                        'System32/WindowsPowerShell/v1.0/powershell.exe'))
        self.assertIn('-File', command)
        self.assertEqual(command[-2:], [str(script), str(config)])
        self.assertTrue(popen.call_args.kwargs['creationflags'] & subprocess.CREATE_NO_WINDOW)


if __name__ == '__main__':
    unittest.main()
