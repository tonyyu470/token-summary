"""Data provenance and visible drawing contracts for the three share posters."""
from copy import deepcopy
from importlib import import_module, util
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/token-summary/src'))


def sample_report():
    return dict(
        year=2026, as_of='2026-12-07', lifetime_as_of='2026-12-07',
        lifetime_tokens=98765432109, annual_tokens=1200,
        platforms=[dict(platform='codex', name='Codex', lifetime_tokens=98765432109,
                        annual_tokens=1200, recorded_tokens=100, annual_recorded_tokens=70)],
        activity=dict(recorded_active_days=36, longest_recorded_streak=4),
        keywords=[dict(keyword='视频', task_count=7), dict(keyword='设计', task_count=4),
                  dict(keyword='编程', task_count=3)],
        representative=dict(status='suggested', title='演示文稿相关创作',
                            topics=['演示文稿'], active_days=8, total_tokens=123456),
        demo=False,
    )


class YearbookStyleTests(unittest.TestCase):
    def renderer(self):
        self.assertIsNotNone(util.find_spec('token_summary.yearbook_styles'),
                             'The approved three-style renderer has not been implemented')
        return import_module('token_summary.yearbook_styles')

    def draw_and_observe(self, report, theme):
        """Observe Pillow's real draw boundary without replacing its rendering."""
        drawn = []
        composites = []
        original = ImageDraw.ImageDraw.text
        original_composite = Image.Image.alpha_composite

        def observe(draw, xy, text, *args, **kwargs):
            font = kwargs.get('font', args[1] if len(args) > 1 else None)
            box = draw.textbbox(xy, text, font=font, anchor=kwargs.get('anchor'),
                                stroke_width=kwargs.get('stroke_width', 0))
            drawn.append((str(text), box, draw._image.size))
            return original(draw, xy, text, *args, **kwargs)

        def composite(surface, image, dest=(0, 0), source=(0, 0)):
            composites.append((surface.size, (dest[0], dest[1], dest[0]+image.width, dest[1]+image.height), image.size))
            return original_composite(surface, image, dest, source)

        with patch.object(ImageDraw.ImageDraw, 'text', new=observe), \
                patch.object(Image.Image, 'alpha_composite', new=composite):
            png = self.renderer().render_style(report, theme)
        with Image.open(BytesIO(png)) as image:
            image.load()
            result = image.copy()
        for text, box, size in drawn:
            with self.subTest(theme=theme, text=text[:35]):
                self.assertGreaterEqual(box[0], 0)
                self.assertGreaterEqual(box[1], 0)
                self.assertLessEqual(box[2], size[0])
                self.assertLessEqual(box[3], size[1])
        self.last_drawing = drawn
        self.last_composites = composites
        return result, ''.join(row[0] for row in drawn)

    def test_cumulative_wins_over_annual_and_keeps_the_exact_integer(self):
        content = self.renderer().style_content(sample_report())
        self.assertEqual(content['metric_value'], 98765432109)
        self.assertEqual(content['exact'], '98,765,432,109 tokens')
        self.assertEqual((content['number'], content['unit']), ('987.7', '亿'))

    def test_unknown_account_never_uses_a_partial_account_or_records_as_the_total(self):
        report = sample_report()
        report['lifetime_tokens'] = report['annual_tokens'] = None
        report['platforms'].append(dict(platform='trae', name='TRAE', lifetime_tokens=None,
                                       annual_tokens=None, recorded_tokens=400,
                                       annual_recorded_tokens=None))
        content = self.renderer().style_content(report)
        self.assertIsNone(content['metric_value'])
        self.assertEqual(content['number'], '暂不可用')
        self.assertEqual(content['exact'], '')
        self.assertIn('本年已记录', content['secondary'])
        self.assertIn('70 tokens', content['secondary'])
        self.assertIn('部分范围', content['secondary'])
        self.assertNotIn('470', content['secondary'])
        self.assertNotIn('98,765,432,109', content['secondary'])

    def test_verified_annual_is_explicitly_separate_when_lifetime_is_unknown(self):
        report = sample_report()
        report['lifetime_tokens'] = None
        content = self.renderer().style_content(report)
        self.assertIsNone(content['metric_value'])
        self.assertEqual(content['secondary'], '本年账号用量 1,200 tokens')

    def test_zero_is_known_and_missing_activity_is_not_invented(self):
        report = sample_report()
        report.update(lifetime_tokens=0, annual_tokens=0, activity={}, keywords=[], representative=None)
        content = self.renderer().style_content(report)
        self.assertEqual(content['number'], '0')
        self.assertEqual(content['exact'], '0 tokens')
        self.assertIsNone(content['active_days'])
        self.assertIsNone(content['work'])
        self.assertEqual(content['keywords'], [])

    def test_historical_year_has_a_separate_cumulative_read_date(self):
        report = sample_report()
        report.update(year=2024, as_of='2024-12-31')
        content = self.renderer().style_content(report)
        self.assertIn('2024.12.31', content['cutoff'])
        self.assertIn('账号累计读取于 2026.12.07', content['cutoff'])

    def test_suggested_themes_do_not_claim_to_be_selected_works(self):
        report = sample_report()
        content = self.renderer().style_content(report)
        self.assertEqual(content['work']['label'], '反复打磨的主题')
        self.assertEqual(content['work']['title'], '演示文稿')
        report['representative'].update(status='selected', title='我的公开年度作品')
        content = self.renderer().style_content(report)
        self.assertEqual(content['work']['label'], '我的年度代表作')
        self.assertEqual(content['work']['title'], '我的公开年度作品')

    def test_all_three_render_actual_data_and_keep_their_distinct_visual_motifs(self):
        report = sample_report()
        for theme in ('rhythm', 'collection', 'echo'):
            with self.subTest(theme=theme):
                image, drawn = self.draw_and_observe(report, theme)
                self.assertEqual(image.size, (1080, 1440))
                self.assertIn('98,765,432,109 tokens', drawn)
                self.assertIn('演示文稿', drawn)
                self.assertIn('反复打磨的主题', drawn)
                self.assertIn('Codex', drawn)
                if theme == 'rhythm':
                    self.assertEqual(image.getpixel((700, 940)), (250, 195, 206))
                    self.assertEqual(image.getpixel((200, 460)), (214, 237, 114))
                elif theme == 'collection':
                    self.assertEqual(image.getpixel((900, 650)), (24, 60, 100))
                    self.assertEqual(image.getpixel((30, 30)), (241, 232, 215))
                else:
                    art = image.crop((740, 450, 1000, 850))
                    bright = sum(1 for r, g, b in art.get_flattened_data() if r > 100 and g > 45)
                    self.assertGreater(bright, 1500, 'The echo contour artwork must be visible')

    def test_decimal_points_share_the_numeral_baseline_in_all_styles(self):
        for theme in ('rhythm', 'collection', 'echo'):
            self.draw_and_observe(sample_report(), theme)
            dots = [(box, size) for text, box, size in self.last_drawing if text == '.']
            self.assertTrue(dots)
            for dot, size in dots:
                digits = [box for text, box, surface in self.last_drawing
                          if len(text) == 1 and text.isdecimal() and surface == size
                          and box[2]-box[0] > 50 and abs(box[1]-dot[1]) < 400]
                self.assertTrue(digits)
                self.assertAlmostEqual(dot[3], max(box[3] for box in digits), delta=8,
                                       msg=f'{theme}: a raised decimal point changes the number visually')

    def test_colored_title_period_sits_on_the_title_baseline(self):
        self.draw_and_observe(sample_report(), 'rhythm')
        period = next(box for text, box, _ in self.last_drawing if text == '。')
        title = next(box for text, box, _ in self.last_drawing if text == '响')
        self.assertGreater(period[1], (title[1]+title[3])/2)
        self.assertAlmostEqual(period[3], title[3], delta=12)

    def test_demo_notice_does_not_overlap_platform_logos(self):
        report = sample_report()
        report['demo'] = True
        report['platforms'] = [dict(platform=k) for k in ('codex', 'workbuddy', 'trae', 'cursor')]
        for theme in ('rhythm', 'collection', 'echo'):
            self.draw_and_observe(report, theme)
            badge = next(box for text, box, _ in self.last_drawing if text == '演示数据')
            logos = [box for surface, box, size in self.last_composites
                     if surface == (2160, 2880) and max(size) < 160]
            for logo in logos:
                overlap = min(badge[2], logo[2]) > max(badge[0], logo[0]) and min(badge[3], logo[3]) > max(badge[1], logo[1])
                self.assertFalse(overlap, f'{theme}: the demo notice covers a platform icon')

    def test_unknown_recorded_scope_does_not_leave_a_closing_bracket_alone(self):
        report = sample_report()
        report.update(lifetime_tokens=None, annual_tokens=None)
        report['platforms'][0]['annual_recorded_tokens'] = 22700
        self.draw_and_observe(report, 'rhythm')
        self.assertNotIn('）', [text for text, _, _ in self.last_drawing])

    def test_large_exact_value_stays_inside_the_postage_frame(self):
        report = sample_report()
        report['lifetime_tokens'] = 10**65 + 123456789012345678901234567890
        self.draw_and_observe(report, 'collection')
        exact_lines = [box for text, box, size in self.last_drawing
                       if size == (1888, 858) and (',' in text or 'tokens' in text)]
        self.assertTrue(exact_lines)
        self.assertLessEqual(max(box[3] for box in exact_lines), 780)

    def test_four_platforms_long_titles_huge_exact_numbers_and_demo_are_visible_without_clipping(self):
        report = sample_report()
        report['platforms'] = [dict(platform=k, name=n, lifetime_tokens=None,
                                    annual_recorded_tokens=None)
                               for k, n in [('codex', 'Codex'), ('workbuddy', 'WorkBuddy'),
                                            ('trae', 'TRAE'), ('cursor', 'Cursor')]]
        report['lifetime_tokens'] = 10**65 + 123456789012345678901234567890
        report['representative'].update(status='selected', title='公开作品与漫长的英文标题 Public Work ' * 12)
        report['demo'] = True
        for theme in ('rhythm', 'collection', 'echo'):
            with self.subTest(theme=theme):
                image, drawn = self.draw_and_observe(report, theme)
                self.assertIn(f"{report['lifetime_tokens']:,} tokens", drawn)
                self.assertIn('演示数据', drawn)
                self.assertIn('我的年度代表作', drawn)
                for name in ('Codex', 'WorkBuddy', 'TRAE', 'Cursor'):
                    self.assertIn(name, drawn)

    def test_unknown_and_empty_reports_render_without_fake_keywords_or_work(self):
        report = sample_report()
        report.update(lifetime_tokens=None, annual_tokens=None, platforms=[], activity={},
                      keywords=[], representative=None)
        for theme in ('rhythm', 'collection', 'echo'):
            with self.subTest(theme=theme):
                _, drawn = self.draw_and_observe(report, theme)
                self.assertIn('暂不可用', drawn)
                self.assertNotIn('反复打磨的主题', drawn)
                self.assertNotIn('我的年度代表作', drawn)
                self.assertNotIn('年度创作关键词', drawn)
                self.assertNotIn('0 tokens', drawn)

    def test_render_does_not_mutate_the_report_and_rejects_unknown_theme(self):
        report = sample_report()
        before = deepcopy(report)
        self.renderer().render_style(report, 'rhythm')
        self.assertEqual(report, before)
        with self.assertRaises(ValueError):
            self.renderer().render_style(report, '../../unexpected')


if __name__ == '__main__':
    unittest.main()
