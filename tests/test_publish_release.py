import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from tools import publish_release


class PublishReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.zip = root / 'HarmonicaPlayer-1.5.8-windows-x64.zip'
        self.checksum = self.zip.with_suffix('.zip.sha256')
        self.paths = (self.zip, self.checksum)
        self.checksum.write_text('checksum', encoding='ascii')
        self.repo = 'owner/repo'
        self.release = {'id': 12, 'draft': True, 'assets': [],
                        'upload_url': 'https://uploads.github.com/example{?name,label}'}

    def test_new_release_is_created_as_draft(self):
        with patch.object(publish_release, 'api', return_value=(201, self.release)) as api:
            publish_release.create_release(self.repo, 'v1.5.8', 'test', 'notes', 'main')
        self.assertTrue(api.call_args.kwargs['payload']['draft'])

    def test_publish_waits_for_both_assets_and_leaves_failed_upload_draft(self):
        with (patch.object(publish_release, 'upload_asset', side_effect=[None, SystemExit(1)]) as upload,
              patch.object(publish_release, 'api') as api):
            with self.assertRaises(SystemExit):
                publish_release.publish_assets(self.repo, self.release, self.paths, 'test', no_clobber=False)
        self.assertEqual(upload.call_count, 2)
        api.assert_not_called()

        with (patch.object(publish_release, 'upload_asset') as upload,
              patch.object(publish_release, 'api', return_value=(200, {'draft': False})) as api):
            publish_release.publish_assets(self.repo, self.release, self.paths, 'test', no_clobber=False)
        self.assertEqual([call.args[1] for call in upload.call_args_list], list(self.paths))
        self.assertFalse(api.call_args.kwargs['payload']['draft'])

    def test_published_asset_conflict_stops_before_any_write(self):
        self.checksum.write_text('local', encoding='ascii')
        self.release.update(draft=False, assets=[{
            'id': 1, 'name': self.checksum.name, 'state': 'uploaded', 'size': 0,
        }])
        with patch.object(publish_release, 'api') as api:
            with self.assertRaises(SystemExit):
                publish_release.publish_assets(self.repo, self.release, self.paths, 'test', no_clobber=False)
        api.assert_not_called()

    def test_zip_requires_the_version_inside_the_package(self):
        with ZipFile(self.zip, 'w') as archive:
            archive.writestr('HarmonicaPlayer/HarmonicaPlayer.exe', b'exe')
            archive.writestr('HarmonicaPlayer/_internal/runtime.dll', b'runtime')
            archive.writestr('HarmonicaPlayer/scores/.git-scores.json', '{}')
            archive.writestr('HarmonicaPlayer/app-version.txt', '1.5.7\n')
        with self.assertRaises(SystemExit):
            publish_release.validate_zip(self.zip, '1.5.8')
