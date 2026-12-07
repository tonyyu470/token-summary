import json
import tempfile
import unittest
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import test_usage
from token_summary.platform_data import PlatformLedger


def dataset(platform='workbuddy', total=120, at='2026-12-01T12:00:00+08:00'):
    return dict(platform=platform, source='test_export',
                records=[dict(id='req-1', task_id='chat-1', at=at, total_tokens=total,
                              input_tokens=100, output_tokens=20, model='model')],
                tasks=[dict(id='chat-1', title='视频设计')], warnings=[])


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.ledger = PlatformLedger(self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def test_repeated_files_and_accounts_are_not_confused(self):
        self.ledger.ingest(dataset())
        self.ledger.ingest(dataset())
        self.ledger.ingest(dataset(), account='second')
        self.ledger.ingest(dataset('trae'))
        rows = self.ledger.datasets()
        self.assertEqual(len(rows), 3)
        self.assertEqual(sum(len(d['records']) for d in rows), 3)
        self.assertEqual(sum(r['total_tokens'] for d in rows for r in d['records']), 360)

    def test_conflicting_duplicate_rolls_back_entire_import(self):
        self.ledger.ingest(dataset())
        new = dataset(total=130)
        new['records'].insert(0, dict(id='new', task_id='chat-1', at=None, total_tokens=7))
        with self.assertRaises(ValueError):
            self.ledger.ingest(new)
        self.assertEqual([r['id'] for r in self.ledger.datasets()[0]['records']], ['req-1'])

    def test_invalid_counts_and_naive_dates_cannot_enter_ledger(self):
        for count in (-1, True, 1.5, '120'):
            with self.subTest(count=count), self.assertRaises(ValueError):
                self.ledger.ingest(dataset(total=count))
        with self.assertRaises(ValueError):
            self.ledger.ingest(dataset(at='2026-12-01T12:00:00'))
        self.assertEqual(self.ledger.datasets(), [])

    def test_different_source_families_need_separate_account_alias(self):
        self.ledger.ingest(dataset())
        other = dataset()
        other['source'] = 'different_observation_of_same_requests'
        with self.assertRaises(ValueError):
            self.ledger.ingest(other)

    def test_drops_unrecognized_body_fields_and_keeps_unknown_time(self):
        raw = dataset(at=None)
        raw['records'][0]['message'] = 'private full conversation'
        raw['tasks'][0]['body'] = 'private full conversation'
        raw['auth'] = 'never persist'
        self.ledger.ingest(raw)
        rows = self.ledger.datasets()
        self.assertIsNone(rows[0]['records'][0]['at'])
        self.assertNotIn('private full conversation', json.dumps(rows))
        self.assertNotIn('never persist', json.dumps(rows))
        self.assertEqual(self.ledger.path.stat().st_mode & 0o777, 0o600)

    def test_adapter_conflict_quarantines_previously_imported_record(self):
        self.ledger.ingest(dataset())
        conflict = dataset()
        conflict['records'] = []
        conflict['diagnostics'] = dict(rejected_record_ids=['req-1'])
        self.ledger.ingest(conflict)
        self.assertEqual(self.ledger.datasets()[0]['records'], [])
        result = self.ledger.ingest(dataset())
        self.assertEqual(result['quarantined_records'], 1)
        self.assertEqual(self.ledger.datasets()[0]['records'], [])

    def test_session_snapshots_cannot_accumulate_new_rows_on_later_import(self):
        original = dataset('trae')
        original['source'] = 'trae_cn_enterprise_json'
        self.ledger.ingest(original)
        changed = dataset('trae')
        changed['source'] = 'trae_cn_enterprise_json'
        changed['records'][0]['id'] = 'different-model-same-session'
        with self.assertRaises(ValueError):
            self.ledger.ingest(changed)
        self.assertEqual(len(self.ledger.datasets()[0]['records']), 1)

    def test_response_alias_prevents_cross_import_double_count(self):
        first=dataset();first['source']='workbuddy_transcript'
        first['records'][0]['id']='event:1'
        first['records'][0]['aliases']=['event:1']
        self.ledger.ingest(first)
        second=dataset();second['source']='workbuddy_transcript'
        second['records'][0]['id']='response:1'
        second['records'][0]['aliases']=['event:1','response:1']
        self.ledger.ingest(second)
        self.assertEqual(sum(r['total_tokens'] for r in self.ledger.datasets()[0]['records']),120)

    def test_cross_import_fork_attribution_is_quarantined(self):
        first=dataset();first['source']='workbuddy_transcript'
        self.ledger.ingest(first)
        second=dataset();second['source']='workbuddy_transcript'
        second['records'][0]['task_id']='fork'
        self.ledger.ingest(second)
        self.assertEqual(self.ledger.datasets()[0]['records'],[])

    def test_date_ambiguity_can_remove_but_never_restore_annual_attribution(self):
        first=dataset();first['source']='workbuddy_transcript'
        self.ledger.ingest(first)
        second=dataset(at=None);second['source']='workbuddy_transcript'
        second['records'][0]['date_quality']='ambiguous'
        self.ledger.ingest(second)
        self.ledger.ingest(first)
        result=self.ledger.datasets()[0]['records'][0]
        self.assertIsNone(result['at'])
        self.assertEqual(result['date_quality'],'ambiguous')

    def test_named_alias_cannot_duplicate_an_existing_automatic_import(self):
        source=dataset();source['source']='workbuddy_transcript'
        self.ledger.ingest(source)
        with self.assertRaises(ValueError):
            self.ledger.ingest(source,account='work')
        self.assertEqual(len(self.ledger.datasets()),1)

    def test_concurrent_first_import_cannot_mix_source_families(self):
        barrier=threading.Barrier(2)
        class Gate(sqlite3.Connection):
            def execute(self,sql,params=()):
                cursor=super().execute(sql,params)
                if sql.startswith('SELECT source FROM sources') and not self.in_transaction:
                    barrier.wait(timeout=3)
                return cursor
        self.ledger.connect=lambda:sqlite3.connect(self.ledger.path,factory=Gate,timeout=5)
        def ingest(source):
            value=dataset('trae');value['source']=source;value['records'][0]['id']=source
            try:
                self.ledger.ingest(value)
                return 'ok'
            except ValueError:
                return 'rejected'
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(ingest,['trae_cn_enterprise_json','trae_local_sqlite']))
        self.assertEqual(sorted(results),['ok','rejected'])
        self.assertEqual(len(self.ledger.datasets()[0]['records']),1)

    def test_session_quarantine_removes_all_rows_and_blocks_new_dimensions(self):
        source=dataset('trae');source['source']='trae_cn_enterprise_json'
        source['records'].append(dict(source['records'][0],id='second-model'))
        self.ledger.ingest(source)
        conflict=dict(source,records=[],diagnostics=dict(rejected_task_ids=['chat-1']))
        self.ledger.ingest(conflict)
        self.assertEqual(self.ledger.datasets()[0]['records'],[])
        third=dict(source,records=[dict(source['records'][0],id='third-model')])
        self.ledger.ingest(third)
        self.assertEqual(self.ledger.datasets()[0]['records'],[])
