import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from core.app_updater import ApplicationUpdater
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
