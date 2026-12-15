import unittest

from ui.theme import DARK, LIGHT


def luminance(color):
    def linear(channel):
        value = int(channel, 16) / 255
        return value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4

    return sum(weight * linear(color[i:i + 2])
               for weight, i in ((.2126, 1), (.7152, 3), (.0722, 5)))


def contrast(foreground, background):
    darker, lighter = sorted(map(luminance, (foreground, background)))
    return (lighter + .05) / (darker + .05)


class ThemeTests(unittest.TestCase):
    def test_text_and_essential_indicators_in_both_themes(self):
        for theme in (LIGHT, DARK):
            for ink, surface in (
                    (theme.text, theme.panel), (theme.text, theme.canvas), (theme.text, theme.fill),
                    (theme.secondary, theme.panel), (theme.secondary, theme.fill),
                    (theme.secondary, theme.canvas), (theme.secondary, theme.selected),
                    (theme.accent, theme.panel), (theme.accent, theme.fill),
                    (theme.accent, theme.selected), (theme.on_accent, theme.accent),
                    (theme.success, theme.canvas), (theme.warning, theme.canvas),
                    (theme.danger, theme.fill)):
                with self.subTest(ink=ink, surface=surface):
                    self.assertGreaterEqual(contrast(ink, surface), 4.5)
            for ink in (theme.border, theme.accent, theme.danger):
                self.assertGreaterEqual(contrast(ink, theme.panel), 3)
