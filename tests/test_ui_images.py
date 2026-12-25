import re
import unittest
from pathlib import Path

from ui.qt import QtGui


class ScreenshotTests(unittest.TestCase):
    def test_local_screenshots_exist_and_decode(self):
        root = Path(__file__).resolve().parents[1]
        docs = root / 'docs'
        references = set()
        for page in (root / 'README.md', docs / 'UI.md', docs / 'AUDIO.md', docs / 'LIBRARY.md'):
            markdown = page.read_text(encoding='utf-8')
            paths = re.findall(r'(?:\]\(|src=")([^"()\s]+\.png)', markdown)
            self.assertTrue(paths, page.name)
            for name in paths:
                with self.subTest(page=page.name, name=name):
                    image = page.parent / name
                    self.assertIn(image.name, [f.name for f in image.parent.iterdir()])
                    self.assertFalse(QtGui.QImage(str(image)).isNull(), str(image))
                    references.add(image)
        self.assertFalse(set((docs / 'images').glob('*.png')) - references)

    def test_player_capture_does_not_keep_blank_picker_height(self):
        folder = Path(__file__).resolve().parents[1] / 'docs' / 'images'
        idle = QtGui.QImage(str(folder / 'mini-dark.png'))
        playing = QtGui.QImage(str(folder / 'mini-playing.png'))
        expanded = QtGui.QImage(str(folder / 'picker-dark.png'))
        self.assertEqual(idle.size(), playing.size())
        self.assertEqual(idle.width(), expanded.width())
        self.assertLess(idle.height(), expanded.height())
