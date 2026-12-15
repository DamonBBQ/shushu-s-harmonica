import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from core.app_updater import ApplicationUpdater
from core.updater import ScoreUpdater
from tools.package_windows_build import package_windows_build
from tools.publish_release import sha256_of, validate_zip


class WindowsBuildPackageTests(unittest.TestCase):
    def test_package_includes_managed_scores_and_passes_release_validation(self):
        with TemporaryDirectory(prefix='口琴 打包 ') as temporary:
            project = Path(temporary)
            app = project / 'dist/HarmonicaPlayer'
            runtime = app / '_internal'
            runtime.mkdir(parents=True)
            (app / 'HarmonicaPlayer.exe').write_bytes(b'executable fixture')
            (app / '我的导出.mid').write_bytes(b'personal export')
            (runtime / 'runtime.dll').write_bytes(b'runtime fixture')

            scores = project / 'scores'
            scores.mkdir()
            (scores / '.git-scores.json').write_text(
                '{"version": 1, "scores": ["曲目.mid"]}', encoding='utf-8')
            (scores / '曲目.mid').write_bytes(b'score fixture')
            (scores / '未收录.mid').write_bytes(b'local score fixture')
            (app / 'scores').mkdir()
            (app / 'scores/本地.mid').write_bytes(b'installed score fixture')

            archive = package_windows_build(project, '1.2.3')
            validate_zip(archive, '1.2.3')
            self.assertEqual(
                archive.with_suffix('.zip.sha256').read_text(encoding='ascii').strip(),
                sha256_of(archive),
            )
            with ZipFile(archive) as package:
                self.assertIsNone(package.testzip())
                self.assertEqual(set(package.namelist()), {
                    'HarmonicaPlayer/HarmonicaPlayer.exe',
                    'HarmonicaPlayer/_internal/runtime.dll',
                    'HarmonicaPlayer/app-version.txt',
                    'HarmonicaPlayer/scores/.git-scores.json',
                    'HarmonicaPlayer/scores/曲目.mid',
                })

            destination = project / 'extracted'
            updater = ApplicationUpdater()
            updater._extract_package(archive, destination)
            updater._validate_package(destination / 'HarmonicaPlayer', '1.2.3')
            self.assertTrue((app / 'scores/本地.mid').is_file())

    def test_rebuilding_keeps_the_previous_directory_and_separates_local_scores_from_zip(self):
        with TemporaryDirectory() as temporary:
            project = Path(temporary)
            old = project / 'dist/HarmonicaPlayer'
            (old / 'scores').mkdir(parents=True)
            (old / 'scores/custom.txt').write_bytes(b'personal music')
            (old / 'scores/song.txt').write_bytes(b'local song')
            (old / 'export.mid').write_bytes(b'personal export')
            app = project / 'build/packaged/HarmonicaPlayer'
            (app / '_internal').mkdir(parents=True)
            (app / 'HarmonicaPlayer.exe').write_bytes(b'executable')
            (app / '_internal/runtime.dll').write_bytes(b'runtime')
            scores = project / 'scores'
            scores.mkdir()
            (scores / '.git-scores.json').write_text(
                '{"version": 1, "scores": ["song.txt", "other.txt"]}', encoding='utf-8')
            (scores / 'song.txt').write_bytes(b'bundled song')
            (scores / 'other.txt').write_bytes(b'other song')

            archive = package_windows_build(project, '1.2.3', from_build=True)
            self.assertEqual((old / 'scores/custom.txt').read_bytes(), b'personal music')
            self.assertEqual((old / 'scores/song.txt').read_bytes(), b'local song')
            self.assertEqual(ScoreUpdater(old / 'scores').managed_score_names(), {'other.txt'})
            backup, = old.parent.glob('HarmonicaPlayer-backup-*')
            self.assertEqual((backup / 'export.mid').read_bytes(), b'personal export')
            with ZipFile(archive) as package:
                self.assertEqual(package.read('HarmonicaPlayer/scores/song.txt'), b'bundled song')
                self.assertNotIn('HarmonicaPlayer/scores/custom.txt', package.namelist())

    def test_failed_build_install_restores_previous_output(self):
        with TemporaryDirectory() as temporary:
            project = Path(temporary)
            old = project / 'dist/HarmonicaPlayer'
            old.mkdir(parents=True)
            (old / 'HarmonicaPlayer.exe').write_bytes(b'previous')
            app = project / 'build/packaged/HarmonicaPlayer'
            (app / '_internal').mkdir(parents=True)
            (app / 'HarmonicaPlayer.exe').write_bytes(b'executable')
            (app / '_internal/runtime.dll').write_bytes(b'runtime')
            scores = project / 'scores'
            scores.mkdir()
            (scores / '.git-scores.json').write_text(
                '{"version": 1, "scores": ["song.txt"]}', encoding='utf-8')
            (scores / 'song.txt').write_bytes(b'bundled song')
            rename = Path.rename

            def fail_install(source, target):
                if source == app:
                    raise PermissionError('busy')
                return rename(source, target)

            with patch.object(Path, 'rename', fail_install):
                with self.assertRaisesRegex(PermissionError, 'busy'):
                    package_windows_build(project, '1.2.3', from_build=True)
            self.assertEqual((old / 'HarmonicaPlayer.exe').read_bytes(), b'previous')
            self.assertFalse(list(old.parent.glob('*.zip')))
