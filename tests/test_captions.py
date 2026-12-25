import unittest

from ui.captions import caption


class CaptionTests(unittest.TestCase):
    def test_version_markers_are_preserved_as_metadata(self):
        for name, group, expected in (
            ('【FF14】心愿 - 歌手', '歌手', ('心愿', '歌手', 'FF14')),
            ('歌手 心愿 单轨调', '歌手', ('心愿', '歌手', '单轨调')),
            ('心愿{歌手}', '歌手', ('心愿', '歌手', '')),
            ('心愿（三角洲口琴）', '', ('心愿', '', '三角洲口琴')),
            ('三角洲行动守夜人口琴-心愿', '', ('心愿', '', '三角洲行动守夜人口琴')),
        ):
            with self.subTest(name=name):
                self.assertEqual(caption(name, group), expected)

    def test_do_not_shorten_unrecognized_names_or_numbered_series(self):
        for name, group in (('load-4', 'load'), ('A-B', ''), ('单音轨', ''), ('【FF14】', '')):
            self.assertEqual(caption(name, group), (name, '', ''))
