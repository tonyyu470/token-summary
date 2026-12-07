import csv
import json
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone

import test_usage
from token_summary.cursor import read_cursor
from token_summary.platform_data import PlatformLedger, import_usage
from token_summary.yearbook import year_summary

HEADER = ['Date','User','Kind','Model','Max Mode','Input (w/ Cache Write)',
          'Input (w/o Cache Write)','Cache Read','Output Tokens','Total Tokens','Cost']


def row(at='2026-12-01T12:00:00Z', **changes):
    value = dict(zip(HEADER,[at,'private@example.test','Included','model-a','No','30','100','50','20','200','-']))
    return dict(value, **changes)


class CursorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.ledger=PlatformLedger(self.root/'data')

    def tearDown(self): self.temp.cleanup()

    def export(self,rows,name='usage.csv',header=HEADER):
        p=self.root/name
        with p.open('w',newline='',encoding='utf-8-sig') as f:
            w=csv.DictWriter(f,fieldnames=header);w.writeheader();w.writerows(rows)
        return p

    def test_exact_components_and_identical_rows_in_one_export_are_preserved(self):
        data=read_cursor(self.export([row(),row()]))
        self.assertEqual(sum(r['total_tokens'] for r in data['records']),400)
        self.assertEqual(data['records'][0]['input_tokens'],180)
        self.assertFalse(data['records'][0]['task_known'])
        self.assertEqual(data['tasks'],[])
        self.assertNotIn('private@example.test',json.dumps(data))
        self.assertFalse(data['coverage']['complete_history'])

    def test_repeat_reordered_and_repriced_export_is_idempotent(self):
        a=row();b=row('2026-12-02T12:00:00Z')
        self.ledger.ingest(read_cursor(self.export([a,b])))
        a['Cost']='1.00';b['Cost']='Free'
        again=read_cursor(self.export([b,a],'reordered.csv'))
        self.assertEqual(self.ledger.ingest(again)['new_records'],0)
        self.assertEqual(sum(r['total_tokens'] for r in self.ledger.datasets()[0]['records']),400)

    def test_distinct_overlapping_snapshots_cannot_double_count(self):
        self.ledger.ingest(read_cursor(self.export([row(),row('2026-12-03T00:00:00Z')])))
        with self.assertRaises(ValueError):
            self.ledger.ingest(read_cursor(self.export([row('2026-12-02T00:00:00Z')],'overlap.csv')))
        self.assertEqual(len(self.ledger.datasets()[0]['records']),2)

    def test_disjoint_snapshots_extend_history_but_same_account_alias_does_not(self):
        first=read_cursor(self.export([row()]))
        second=read_cursor(self.export([row('2026-12-03T12:00:00Z')],'next.csv'))
        self.ledger.ingest(first)
        self.ledger.ingest(second)
        self.assertEqual(len(self.ledger.datasets()[0]['records']),2)
        with self.assertRaises(ValueError): self.ledger.ingest(first,account='another-alias')
        third=read_cursor(self.export([row('2026-12-04T12:00:00Z')],'third.csv'))
        with self.assertRaises(ValueError): self.ledger.ingest(third,account='another-alias')

    def test_missing_timezone_does_not_become_local_day_and_blocks_merging(self):
        data=read_cursor(self.export([row('2026-12-01 12:00:00')]))
        self.assertIsNone(data['records'][0]['at'])
        self.ledger.ingest(data)
        with self.assertRaises(ValueError):
            self.ledger.ingest(read_cursor(self.export([row('2026-12-05T00:00:00Z')],'new.csv')))

    def test_missing_user_cannot_bypass_cross_alias_guard_in_either_order(self):
        named=read_cursor(self.export([row()]))
        blank=row();blank.pop('User')
        unnamed=read_cursor(self.export([blank],'no-user.csv',header=[h for h in HEADER if h!='User']))
        for i,(first,second) in enumerate(((named,unnamed),(unnamed,named))):
            with self.subTest(order=i):
                ledger=PlatformLedger(self.root/f'identity-{i}')
                ledger.ingest(first,account='original')
                with self.assertRaises(ValueError):ledger.ingest(second,account='another')
                self.assertEqual(sum(r['total_tokens'] for d in ledger.datasets() for r in d['records']),200)

    def test_known_users_cannot_share_one_alias_even_in_nonoverlapping_exports(self):
        first=read_cursor(self.export([row()]))
        other=read_cursor(self.export([row('2026-12-05T00:00:00Z',User='second@example.test')],'second.csv'))
        self.ledger.ingest(first)
        with self.assertRaises(ValueError):self.ledger.ingest(other)
        # Truly distinct known users may have separate account aliases.
        self.ledger.ingest(other,account='second')
        self.assertEqual(len(self.ledger.datasets()),2)
        directory_data=read_cursor(self.root)
        fresh=PlatformLedger(self.root/'fresh')
        with self.assertRaises(ValueError):fresh.ingest(directory_data)
        self.assertEqual(fresh.datasets(),[])

    def test_invalid_counters_and_mismatched_total_reject_the_file(self):
        for field,value in [('Total Tokens','201'),('Output Tokens','-2'),('Cache Read','1.5'),
                            ('Total Tokens',str(2**63)),('Total Tokens',''),('Total Tokens','nan')]:
            with self.subTest(field=field,value=value),self.assertRaises(ValueError):
                read_cursor(self.export([row(**{field:value})]))

    def test_multiple_users_and_empty_actor_mix_are_not_a_personal_report(self):
        for actor in ('someone@else.test',''):
            with self.subTest(actor=actor),self.assertRaises(ValueError):
                read_cursor(self.export([row(),row(**{'User':actor})]))

    def test_new_header_without_cache_write_and_old_without_kind(self):
        data=row(**{'Input (w/ Cache Write)':'0','Total Tokens':'170'})
        data.pop('Input (w/ Cache Write)');data.pop('Kind')
        header=[h for h in HEADER if h not in ('Input (w/ Cache Write)','Kind')]
        self.assertEqual(read_cursor(self.export([data],header=header))['records'][0]['total_tokens'],170)

    def test_duplicate_header_and_malformed_rows_are_rejected(self):
        p=self.root/'bad.csv'
        p.write_text('Date,Date,Model,Total Tokens\na,b,c,1\n')
        with self.assertRaises(ValueError): read_cursor(p)
        self.export([row()])
        with (self.root/'usage.csv').open('a') as f:f.write('truncated,row\n')
        with self.assertRaises(ValueError): read_cursor(self.root/'usage.csv')

    def test_directory_overlap_is_rejected_instead_of_partial_sum(self):
        self.export([row(),row('2026-12-03T00:00:00Z')])
        self.export([row('2026-12-02T00:00:00Z')],'overlap.csv')
        with self.assertRaises(ValueError): read_cursor(self.root)

    def test_import_and_annual_activity_do_not_invent_tasks_or_account_totals(self):
        store=test_usage.UsageStore(self.root/'codex',self.root/'ledger')
        import_usage(store,'cursor',str(self.export([row(),row('2026-12-02T12:00:00Z')])))
        r=year_summary(store,year=2026,platforms='cursor',refresh=False,now=datetime(2026,12,7,tzinfo=timezone.utc))
        self.assertIsNone(r['lifetime_tokens'])
        self.assertIsNone(r['annual_tokens'])
        self.assertEqual(r['platforms'][0]['annual_recorded_tokens'],400)
        self.assertEqual(r['activity']['recorded_active_days'],2)
        self.assertEqual(r['candidates'],[])
        self.assertEqual(r['keywords'],[])

    def test_missing_file_is_not_verified_zero(self):
        result=read_cursor(self.root/'missing.csv')
        self.assertFalse(result['coverage']['source_available'])
        self.assertTrue(result['warnings'])
