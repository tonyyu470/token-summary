import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import test_usage as fixtures
from test_usage import record, usage
from token_summary.share import share_summary, export_share, keyword_summary


class ShareTests(unittest.TestCase):
    def setUp(self):
        fixtures.StoreTests.setUp(self)
        self.account = dict(status='ok', source='codex_app_server', method='account/usage/read',
                            fetched_at='2026-11-05T00:00:00+00:00', lifetime_tokens=10000,
                            peak_daily_tokens=7000, daily=[
                                dict(date='2026-11-01', total_tokens=7000),
                                dict(date='2026-11-02', total_tokens=2000),
                                dict(date='2026-11-03', total_tokens=1000)],
                            daily_through='2026-11-03', warnings=[], error=None)
        self.reader = patch('token_summary.share.read_account_usage', return_value=self.account, create=True)
        self.read_account = self.reader.start()
        self.addCleanup(self.reader.stop)
    tearDown = fixtures.StoreTests.tearDown
    thread = fixtures.StoreTests.thread

    def turns(self, rows):
        with closing(sqlite3.connect(self.home / 'thread_history_1.sqlite')) as c, c:
            c.execute('CREATE TABLE thread_turns (thread_id TEXT, turn_id TEXT, status TEXT, '
                      'started_at INTEGER, completed_at INTEGER, duration_ms INTEGER)')
            c.executemany('INSERT INTO thread_turns VALUES (?,?,?,?,?,?)', rows)

    def test_shared_snapshot_week_peak_root_and_duration_union(self):
        self.thread('a', [record('a', 'r1', '2026-11-01T15:59:59Z', usage(100, 10)),
                          record('a', 'r2', '2026-11-01T16:00:00Z', usage(200, 20))], title='制作视频')
        self.thread('b', [record('b', 'r3', '2026-11-03T00:00:00Z', usage(300, 30))], parent='a')
        self.thread('c', [], tokens=80, title='视频投放')
        s = 1793836800
        self.turns([('a', 't1', 'completed', s, s + 100, 100000),
                    ('b', 't2', 'completed', s + 50, s + 150, 100000),
                    ('a', 'open', 'inProgress', s + 200, None, None),
                    ('a', 'bad', 'completed', s, s + 1000, 100),
                    ('b', 'inherited', 'completed', 1700000000, 1700000010, 10000)])
        report = share_summary(self.store, now=datetime(2026, 11, 5, tzinfo=timezone.utc))
        self.assertEqual(report['lifetime_tokens'], 10000)
        self.assertEqual(report['local_lifetime_tokens'], 740)
        self.assertEqual(report['scope']['lifetime_tokens'], 'codex_account')
        self.assertEqual(report['week']['total_tokens'], 3000)
        self.assertEqual(report['week']['date_basis'], 'codex_service_dates')
        self.assertEqual(report['peak_day']['date'], '2026-11-01')
        self.assertEqual(report['peak_day']['total_tokens'], 7000)
        self.assertEqual(report['top_task']['total_tokens'], 660)
        self.assertEqual(report['runtime']['total_ms'], 150000)
        self.assertEqual(report['runtime']['valid_intervals'], 2)
        self.assertEqual(report['runtime']['unfinished_intervals'], 1)
        self.assertEqual(report['runtime']['inconsistent_intervals'], 1)
        self.assertEqual(report['runtime']['inherited_intervals'], 1)
        self.assertEqual(report['coverage']['undated_tokens'], 80)
        again = share_summary(self.store, now=datetime(2026, 11, 5, tzinfo=timezone.utc))
        self.assertEqual(again['runtime']['total_ms'], 150000)

    def test_missing_history_is_unavailable_and_zero_usage_has_no_peak(self):
        (self.home / 'thread_history_backup.sqlite').touch()
        self.account.update(lifetime_tokens=0, peak_daily_tokens=0, daily=[], daily_through=None)
        r = share_summary(self.store)
        self.assertIsNone(r['runtime']['total_ms'])
        self.assertIsNone(r['peak_day'])
        self.assertIsNone(r['top_task'])
        self.assertEqual(r['keywords'], [])

    def test_keyword_document_frequency_ignores_paths_and_repetition(self):
        rows = [dict(id='a', title='视频 视频 视频 投放'), dict(id='b', title='视频与投放'),
                dict(id='c', title='开发插件 /Users/private/secret https://secret.test/hidden'),
                dict(id='d', title='设计插件')]
        keywords = keyword_summary(rows, self.data)
        counts = {r['keyword']: r['task_count'] for r in keywords}
        self.assertEqual(counts, {'投放': 2, '插件': 2, '视频': 2})

    def test_png_and_sidecar_render_exact_data_with_preview_label(self):
        self.thread('a', [record('a', 'r1', '2026-11-05T00:00:00Z', usage(123456789012, 987654321))],
                    title='超长任务名称' * 35 + '<script>')
        result = export_share(self.store)
        from PIL import Image
        with Image.open(result['path']) as im:
            self.assertEqual(im.size, (1080, 1440))
            self.assertEqual(im.format, 'PNG')
        report = json.loads(Path(result['data_path']).read_text())
        self.assertEqual(report['lifetime_tokens'], 10000)
        self.assertEqual(report['local_lifetime_tokens'], 124444443333)
        self.assertEqual(report['marketplace_status'], 'pending')
        self.assertEqual(report['cta'], '')
        self.assertEqual(Path(result['path']).stat().st_mode & 0o777, 0o600)

    def test_hidden_task_does_not_leak_through_keywords(self):
        self.thread('a', [record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10))], title='acmeclient')
        result = export_share(self.store, hide_task_title=True)
        self.assertEqual(result['summary']['keywords'], [])
        self.assertNotIn('acmeclient', Path(result['data_path']).read_text())

    def test_account_failure_never_falls_back_to_local_total(self):
        self.thread('a', [record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10))])
        self.account.update(status='unavailable', lifetime_tokens=None, peak_daily_tokens=None,
                            daily=None, daily_through=None, error='账号用量不可用')
        result = export_share(self.store)
        self.assertIsNone(result['summary']['lifetime_tokens'])
        self.assertIsNone(result['summary']['week']['total_tokens'])
        self.assertEqual(result['summary']['local_lifetime_tokens'], 110)
        self.assertIn('账号用量不可用', result['summary']['warnings'])

    def test_missing_daily_data_preserves_account_peak_but_not_a_local_date(self):
        self.thread('a', [record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10))])
        self.account.update(daily=None, daily_through=None)
        result = share_summary(self.store)
        self.assertEqual(result['lifetime_tokens'], 10000)
        self.assertIsNone(result['week']['total_tokens'])
        self.assertEqual(result['peak_day'], dict(date=None, total_tokens=7000, source='codex_account'))

    def test_partial_daily_history_is_not_a_complete_week(self):
        self.account['daily'] = [dict(date='2026-11-03', total_tokens=1000)]
        result = share_summary(self.store, now=datetime(2026, 11, 5, tzinfo=timezone.utc))
        self.assertIsNone(result['week']['total_tokens'])
        self.assertIsNone(result['peak_day']['date'])

    def test_account_snapshot_is_refetched_instead_of_reusing_a_screenshot(self):
        a = share_summary(self.store)
        self.account.update(lifetime_tokens=12000)
        b = share_summary(self.store)
        self.assertEqual((a['lifetime_tokens'], b['lifetime_tokens']), (10000, 12000))
        self.assertEqual(self.read_account.call_count, 2)
