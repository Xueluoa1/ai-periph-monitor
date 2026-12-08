"""Transparent text edges carry only the foreground colour and glyph coverage."""
import unittest
from dataclasses import replace

from widget_text import TextRun, glyph_pixels


class WidgetTextTests(unittest.TestCase):
    def test_device_symbols_have_distinct_smooth_silhouettes(self):
        from desktop_widget import DEVICE_ICONS
        shapes = set()
        for symbol in DEVICE_ICONS.values():
            run = TextRun(symbol, 'Segoe MDL2 Assets', 20, False, '#abcdef', 20, 24, False, False)
            alpha = glyph_pixels(run)[3::4]
            self.assertGreater(len(set(alpha)), 16)
            shapes.add(alpha)
        self.assertEqual(len(shapes), len(DEVICE_ICONS))

    def test_small_text_at_fractional_dpi_has_smooth_coverage(self):
        for scale in (1, 1.25, 1.5):
            for text, family, size in (('设备电量', 'Microsoft YaHei UI', 8),
                                       ('48%', 'Segoe UI', 16)):
                with self.subTest(scale=scale, text=text):
                    run = TextRun(text, family, size * 96 / 72 * scale, False, '#ffffff',
                                  round(90 * scale), round(35 * scale), False, False)
                    alpha = glyph_pixels(run)[3::4]
                    self.assertEqual(len(alpha), run.width * run.height)
                    self.assertGreater(len(set(alpha)), 32)
                    self.assertGreater(max(alpha), 200)

    def test_chinese_and_percentage_glyphs_have_premultiplied_edges(self):
        run = TextRun('键盘 48%', 'Microsoft YaHei UI', 18, True, '#2879a3', 144, 36, False, False)
        pixels = glyph_pixels(run)
        self.assertIn(0, pixels[3::4])
        self.assertIn(255, pixels[3::4])
        self.assertGreater(len(set(pixels[3::4])), 4)
        for b,g,r,a in zip(pixels[::4],pixels[1::4],pixels[2::4],pixels[3::4]):
            self.assertEqual((r,g,b), tuple((a * n + 127) // 255 for n in (0x28,0x79,0xa3)))
        self.assertEqual(pixels[3::4],glyph_pixels(replace(run,color='#eeeeee'))[3::4])
