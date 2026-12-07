import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch

import test_usage as fixtures
from test_usage import record, usage
from token_summary.yearbook import year_summary, select_work
from token_summary.platform_data import PlatformLedger
from test_platform_data import dataset


NOW = datetime(2026, 12, 7, 8, tzinfo=timezone.utc)


class YearbookTests(unittest.TestCase):
    def setUp(self):
        fixtures.StoreTests.setUp(self)
        self.account = dict(status='ok', lifetime_tokens=10000, daily=[
            dict(date='2025-12-31', total_tokens=5000),
            dict(date='2026-01-01', total_tokens=2000),
            dict(date='2026-01-02', total_tokens=1000),
            dict(date='2026-12-06', total_tokens=2000)], daily_through='2026-12-06',
            peak_daily_tokens=5000, error=None, warnings=[], source='codex_app_server')
        self.reader = patch('token_summary.yearbook.read_account_usage', return_value=self.account)
        self.reader.start()
        self.addCleanup(self.reader.stop)

    tearDown = fixtures.StoreTests.tearDown
    thread = fixtures.StoreTests.thread

    def summary(self, **kw):
        return year_summary(self.store, year=2026, platforms='codex', now=NOW, **kw)

    def test_year_total_is_not_lifetime_and_task_usage_is_filtered_by_event(self):
        path = self.thread('a', [record('a', 'old', '2025-12-31T12:00:00Z', usage(900, 100)),
                          record('a', 'new', '2026-01-02T00:00:00Z', usage(100, 20))], title='制作视频')
        lines = path.read_text().splitlines()
        lines[0] = json.dumps(fixtures.meta('a', at='2025-12-01T00:00:00Z'))
        path.write_text('\n'.join(lines) + '\n')
        with closing(sqlite3.connect(self.home / 'state_5.sqlite')) as db, db:
            db.execute('UPDATE threads SET created_at=1764547200 WHERE id=?', ('a',))
        r = self.summary()
        self.assertEqual(r['lifetime_tokens'], 10000)
        self.assertEqual(r['annual_tokens'], 5000)
        self.assertEqual(r['top_task']['total_tokens'], 120)
        self.assertEqual(r['activity']['recorded_active_days'], 1)
        self.assertEqual(r['peak_day']['date'], '2026-01-01')
        self.assertEqual(r['peak_day']['total_tokens'], 2000)
        self.assertEqual(r['platforms'][0]['date_basis'], 'codex_service_dates')

    def test_partial_account_daily_never_becomes_full_year(self):
        self.account['daily'] = self.account['daily'][1:]
        r = self.summary()
        self.assertEqual(r['lifetime_tokens'], 10000)
        self.assertIsNone(r['annual_tokens'])
        self.assertIsNone(r['peak_day'])

    def test_all_selected_platforms_must_be_known_for_aggregate(self):
        PlatformLedger(self.data).ingest(dataset())
        r = year_summary(self.store, year=2026, platforms='codex,workbuddy,trae', now=NOW)
        self.assertIsNone(r['lifetime_tokens'])
        self.assertIsNone(r['annual_tokens'])
        self.assertEqual(r['platforms'][0]['lifetime_tokens'], 10000)
        self.assertEqual(r['platforms'][1]['recorded_tokens'], 120)
        self.assertIsNone(r['platforms'][2]['recorded_tokens'])
        self.assertNotEqual(r['platforms'][1]['recorded_tokens'], 0)

    def test_private_default_does_not_leak_titles_in_json_or_keywords(self):
        self.thread('a', [record('a', 'new', '2026-12-01T00:00:00Z', usage(100, 20))],
                    title='acmeclient 邮箱 client@secret.example /Users/private 合同 视频')
        raw = json.dumps(self.summary(), ensure_ascii=False)
        for value in ['acmeclient', 'client@secret.example', '/Users/private']:
            self.assertNotIn(value, raw)
        self.assertIn('视频', raw)

    def test_representative_is_explicitly_selected_and_public_title_opt_in(self):
        self.thread('a', [record('a', 'r1', '2026-12-01T00:00:00Z', usage(300, 30))], title='视频研究')
        self.thread('b', [record('b', 'r2', '2026-12-02T00:00:00Z', usage(100, 20))], title='我的网站')
        r = self.summary()
        self.assertEqual(r['representative']['status'], 'suggested')
        selection = next(t for t in r['candidates'] if t['key'] == 'codex:default:b')
        select_work(self.store, year=2026, task_key=selection['key'], public_title='我的年度网站')
        again = self.summary()
        self.assertEqual(again['representative']['status'], 'selected')
        self.assertEqual(again['representative']['title'], '我的年度网站')
        self.assertEqual(again['representative']['total_tokens'], 120)
        with self.assertRaises(ValueError):
            select_work(self.store, year=2026, task_key='codex:default:missing')

    def test_runtime_clips_year_and_unions_overlapping_tasks(self):
        self.thread('a', [record('a', 'r1', '2026-01-01T00:00:00Z', usage(10, 2))])
        self.store.sync()
        start = int(datetime(2025, 12, 31, 16, tzinfo=timezone.utc).timestamp() * 1000)
        with closing(self.store.connect()) as db, db:
            db.executemany('INSERT INTO runtime_intervals VALUES (?,?,?,?,?,?)', [
                ('a','t1', start-10000, start+20000, 'completed','valid'),
                ('a','t2', start+10000, start+30000, 'completed','valid')])
        self.assertEqual(self.summary(refresh=False)['runtime']['total_ms'], 30000)

    def test_zero_is_known_and_invalid_periods_are_rejected(self):
        self.account.update(lifetime_tokens=0, daily=[], daily_through=None, peak_daily_tokens=0)
        r = self.summary()
        self.assertEqual(r['annual_tokens'], 0)
        self.assertEqual(r['lifetime_tokens'], 0)
        with self.assertRaises(ValueError):
            year_summary(self.store, year=2027, now=NOW)
        with self.assertRaises(ValueError):
            year_summary(self.store, platforms='codex,unknown', now=NOW)

    def test_session_aggregate_is_not_assigned_to_start_year_or_activity_day(self):
        exported = dataset('trae', total=120, at='2026-12-01T00:00:00Z')
        exported['records'][0]['granularity'] = 'session_snapshot'
        exported['source'] = 'trae_cn_enterprise_json'
        PlatformLedger(self.data).ingest(exported)
        r = year_summary(self.store, year=2026, platforms='trae', now=NOW, refresh=False)
        self.assertEqual(r['platforms'][0]['recorded_tokens'], 120)
        self.assertIsNone(r['platforms'][0]['annual_recorded_tokens'])
        self.assertEqual(r['activity']['recorded_active_days'], 0)
        self.assertEqual(r['candidates'], [])

    def test_auto_refresh_does_not_import_same_root_into_a_second_alias(self):
        native=dataset();native['source']='workbuddy_transcript'
        PlatformLedger(self.data).ingest(native, account='work')
        with patch('token_summary.workbuddy.read_workbuddy', return_value=native):
            r=year_summary(self.store,year=2026,platforms='workbuddy',now=NOW)
        self.assertEqual(r['platforms'][0]['recorded_tokens'],120)
        self.assertEqual(len(r['candidates']),1)

    def test_empty_codex_output_directory_does_not_trigger_account_read(self):
        from tempfile import TemporaryDirectory
        from token_summary.store import UsageStore
        with TemporaryDirectory() as temp:
            store=UsageStore(temp+'/codex')
            with patch('token_summary.yearbook.read_account_usage',side_effect=AssertionError('unexpected account read')):
                r=year_summary(store,year=2026,now=NOW,refresh=False)
            self.assertEqual(r['platforms'],[])
            self.assertIsNone(r['lifetime_tokens'])

    def test_orphan_agent_tokens_do_not_become_representatives_or_keywords(self):
        native=dataset();native['tasks'][0]['is_agent']=True
        PlatformLedger(self.data).ingest(native)
        r=year_summary(self.store,year=2026,platforms='workbuddy',now=NOW,refresh=False)
        self.assertEqual(r['platforms'][0]['recorded_tokens'],120)
        self.assertEqual(r['candidates'],[])
        self.assertEqual(r['keywords'],[])

    def test_empty_failed_refresh_retains_warning_with_cached_rows(self):
        native=dataset();native['source']='workbuddy_transcript'
        PlatformLedger(self.data).ingest(native)
        failed=dict(native,records=[],warnings=['读取失败 sentinel'])
        with patch('token_summary.workbuddy.read_workbuddy',return_value=failed):
            r=year_summary(self.store,year=2026,platforms='workbuddy',now=NOW)
        self.assertIn('读取失败 sentinel',r['warnings'])

    def test_historical_report_exposes_distinct_lifetime_timestamp(self):
        self.account['fetched_at']='2026-12-07T08:00:00+00:00'
        r=year_summary(self.store,year=2025,platforms='codex',now=NOW)
        self.assertEqual(r['annual_tokens'],5000)
        self.assertEqual(r['as_of'],'2025-12-31')
        self.assertEqual(r['lifetime_as_of'],'2026-12-07')

    def test_private_share_warnings_do_not_include_source_filenames(self):
        p=self.home/'sessions'/'private-client@example.test.jsonl'
        p.parent.mkdir(exist_ok=True);p.write_text('invalid')
        serialized=json.dumps(self.summary(),ensure_ascii=False)
        self.assertNotIn('private-client',serialized)
        self.assertIn('日志',serialized)
