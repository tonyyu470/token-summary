import json
import unittest
from pathlib import Path
from PIL import Image
from unittest.mock import patch

import test_yearbook as yearfixtures
from test_usage import record, usage
from token_summary.yearbook import export_yearbook


class YearbookDeliveryTests(unittest.TestCase):
    setUp = yearfixtures.YearbookTests.setUp
    tearDown = yearfixtures.YearbookTests.tearDown
    thread = yearfixtures.YearbookTests.thread
    def test_all_four_platforms_render_in_each_theme(self):
        from token_summary.yearbook import year_summary
        from token_summary.yearbook_image import render_yearbook
        from io import BytesIO
        report=year_summary(self.store,year=2026,platforms='all',refresh=False)
        self.assertEqual([p['platform'] for p in report['platforms']],['codex','workbuddy','trae','cursor'])
        for theme in ('ink','paper','orbit'):
            with self.subTest(theme=theme),Image.open(BytesIO(render_yearbook(report,theme=theme))) as image:
                self.assertEqual(image.size,(1080,1440))

    def test_all_themes_export_private_exact_reviewable_files(self):
        self.thread('a', [record('a','r','2026-12-01T00:00:00Z',usage(100,20))],
                    title='secret-client 视频 <script>alert(1)</script>')
        for theme in ('ink', 'paper', 'orbit'):
            with self.subTest(theme=theme):
                result = export_yearbook(self.store, year=2026, platforms='codex', theme=theme)
                with Image.open(result['path']) as image:
                    self.assertEqual(image.size, (1080,1440))
                html = Path(result['review_path']).read_text()
                self.assertNotIn('secret-client', html)
                self.assertNotIn('<script>alert(1)</script>', html)
                self.assertIn('10,000', html)
                self.assertIn('data:image/png;base64,', html)
                self.assertNotIn('插件市场',html)
                data = json.loads(Path(result['data_path']).read_text())
                self.assertEqual(data['lifetime_tokens'],10000)
                for key in ('path','review_path','data_path'):
                    self.assertEqual(Path(result[key]).stat().st_mode & 0o777,0o600)

    def test_public_titles_are_html_escaped_and_unknowns_render(self):
        self.thread('a',[record('a','r','2026-12-01T00:00:00Z',usage(100,20))],
                    title='</script><script>alert(1)</script>')
        self.account.update(lifetime_tokens=None,daily=None)
        result = export_yearbook(self.store, year=2026, platforms='codex', private=False)
        html = Path(result['review_path']).read_text()
        self.assertNotIn('</script><script>alert(1)</script>', html)
        self.assertIn('暂不可用',html)

    def test_invalid_theme_cannot_create_arbitrary_files(self):
        with self.assertRaises(ValueError):
            export_yearbook(self.store, theme='../../outside')

    def test_new_approved_styles_are_selectable_and_delivered_together(self):
        self.thread('a',[record('a','r','2026-12-01T00:00:00Z',usage(100,20))],title='视频设计')
        result=export_yearbook(self.store,year=2026,platforms='codex')
        self.assertEqual(result['theme'],'rhythm')
        self.assertEqual([s['theme'] for s in result['styles']],['rhythm','collection','echo'])
        data=json.loads(Path(result['data_path']).read_text())
        self.assertEqual(data['lifetime_tokens'],10000)
        for style in result['styles']:
            with Image.open(style['path']) as image:
                self.assertEqual(image.size,(1080,1440))
            self.assertEqual(Path(style['path']).stat().st_mode & 0o777,0o600)
        page=Path(result['review_path']).read_text()
        for theme in ('rhythm','collection','echo'):
            self.assertIn(f'data-theme="{theme}"',page)
            self.assertIn(f'value="{theme}"',page)
        self.assertNotIn('value="ink"',page)
        self.assertIn('aria-pressed=',page)

    def test_legacy_theme_remains_explicitly_available(self):
        result=export_yearbook(self.store,year=2026,platforms='codex',theme='paper')
        self.assertEqual(result['theme'],'paper')
        self.assertIn('value="paper"',Path(result['review_path']).read_text())
