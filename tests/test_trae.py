import importlib
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_usage  # Establish the plugin source path used by the test suite.


def enterprise_item(session='session-a', **changes):
    item = dict(
        start_time=1780012345, user_id='synthetic-user', email='private@example.test',
        account_type=1, client='ide', model_name='model-a', model_type='Chat',
        model_source='Trae', session_id=session,
        usage=dict(prompt_tokens=8000, completion_tokens=2000, total_tokens=10000,
                   cache_creation_input_tokens=0, cache_read_input_tokens=1000),
        total_cost='0.800000', total_cost_currency='CNY', consumption_source='mixed',
        model_call_count=2, scene='Chat',
        departments=[dict(department_id='dept-a', name='Private department', full_path='Private/path')],
    )
    item.update(changes)
    return item


def envelope(items, pagination=None):
    data = dict(items=items)
    if pagination is not None:
        data['pagination'] = pagination
    return dict(code=0, message='success', request_id='synthetic-request', data=data)


class TraeTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('token_summary.trae'),
                             'TRAE needs a working offline usage adapter')
        self.read = importlib.import_module('token_summary.trae').read_trae
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write_json(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def database(self, name, turns):
        path = self.root / name
        with closing(sqlite3.connect(path)) as conn:
            conn.execute('CREATE TABLE chat_turn (session_id TEXT, turn_id TEXT, '
                         'created_at INTEGER, updated_at INTEGER, context TEXT)')
            conn.execute('CREATE TABLE history_v2 (token_usage INTEGER)')
            conn.execute('INSERT INTO history_v2 VALUES (987654321)')
            for turn in turns:
                context = dict(prompt='PRIVATE BODY MUST NOT APPEAR',
                               token_usage=turn.get('usage', dict(
                                   prompt_tokens=100, completion_tokens=30, total_tokens=130,
                                   cache_read_input_tokens=60, reasoning_tokens=20)),
                               persist_user_message_context=dict(model_info=dict(config_name='model-a')))
                context.update(turn.get('context', {}))
                conn.execute('INSERT INTO chat_turn VALUES (?,?,?,?,?)',
                             (turn.get('session', 'session-a'), turn.get('turn', 'turn-a'),
                              turn.get('at', 1780012345), turn.get('updated', 1780012350),
                              json.dumps(context)))
            conn.commit()
        return path

    def test_official_json_keeps_cache_inside_total_and_omits_private_metadata(self):
        path = self.write_json('usage.json', envelope([enterprise_item()]))
        result = self.read(path)
        self.assertEqual(result['platform'], 'trae')
        self.assertEqual(result['source'], 'trae_cn_enterprise_json')
        self.assertEqual(len(result['records']), 1)
        row = result['records'][0]
        self.assertEqual(row.get('granularity'), 'session_snapshot')
        self.assertEqual((row['input_tokens'], row['output_tokens'], row['total_tokens']), (8000, 2000, 10000))
        self.assertEqual(row['at'], '2026-05-28T23:52:25+00:00')
        self.assertEqual(result['tasks'][0]['id'], row['task_id'])
        self.assertFalse(result['coverage']['complete_history'])
        output = json.dumps(result)
        self.assertNotIn('private@example', output)
        self.assertNotIn('Private/path', output)
        self.assertNotIn('session-a', output)

    def test_same_session_distinct_model_and_department_rows_are_not_collapsed(self):
        a = enterprise_item()
        b = enterprise_item(model_name='model-b')
        c = enterprise_item(departments=[dict(department_id='dept-b')])
        result = self.read(self.write_json('usage.json', envelope([a, b, c])))
        self.assertEqual(sum(row['total_tokens'] for row in result['records']), 30000)
        self.assertEqual(len(result['tasks']), 1)
        self.assertEqual(len({row['id'] for row in result['records']}), 3)

    def test_duplicate_files_and_identical_session_snapshots_count_once(self):
        self.write_json('one.json', envelope([enterprise_item()]))
        self.write_json('copy.json', envelope([enterprise_item()]))
        newer = envelope([enterprise_item(), enterprise_item('session-b')])
        newer['request_id'] = 'another-request'
        self.write_json('expanded.json', newer)
        result = self.read(self.root)
        self.assertEqual(sum(row['total_tokens'] for row in result['records']), 20000)
        self.assertEqual(len(result['records']), 2)

    def test_different_snapshots_of_one_session_are_rejected_not_added_or_maxed(self):
        first = self.write_json('one.json', envelope([enterprise_item()]))
        task = self.read(first)['records'][0]['task_id']
        self.write_json('two.json', envelope([enterprise_item(model_name='model-b'), enterprise_item('session-b')]))
        result = self.read(self.root)
        self.assertEqual(sum(row['total_tokens'] for row in result['records']), 10000)
        self.assertTrue(result['warnings'])
        self.assertGreater(result['diagnostics']['rejected_records'], 0)
        self.assertEqual(result['diagnostics'].get('rejected_task_ids'), [task])

    def test_duplicate_subset_quarantines_the_whole_previously_imported_session(self):
        path = self.write_json('usage.json', envelope([
            enterprise_item(), enterprise_item(model_name='model-b')]))
        original = self.read(path)
        self.assertEqual(sum(row['total_tokens'] for row in original['records']), 20000)
        task = original['records'][0]['task_id']
        self.write_json('usage.json', envelope([enterprise_item(), enterprise_item()]))
        conflict = self.read(path)
        self.assertEqual(conflict['records'], [])
        self.assertEqual(conflict['diagnostics'].get('rejected_task_ids'), [task])

    def test_invalid_usage_or_department_quarantines_identifiable_enterprise_session(self):
        path = self.write_json('usage.json', envelope([enterprise_item()]))
        task = self.read(path)['records'][0]['task_id']
        for change in [dict(usage={'total_tokens': -1}), dict(departments='invalid'),
                       dict(departments=[{'name': 'missing stable id'}])]:
            with self.subTest(change=change):
                self.write_json('usage.json', envelope([enterprise_item(**change), enterprise_item('safe-session')]))
                result = self.read(path)
                self.assertEqual(result['diagnostics'].get('rejected_task_ids'), [task])
                self.assertEqual(sum(row['total_tokens'] for row in result['records']), 10000)

    def test_conflict_identifiers_allow_the_ledger_to_remove_previous_imports(self):
        from token_summary.platform_data import PlatformLedger
        path = self.write_json('one.json', envelope([enterprise_item()]))
        original = self.read(path)
        ledger = PlatformLedger(self.root / 'ledger')
        ledger.ingest(original)
        self.write_json('two.json', envelope([enterprise_item(model_name='model-b')]))
        conflict = self.read(self.root)
        self.assertIn(original['records'][0]['id'], conflict['diagnostics'].get('rejected_record_ids', []))
        ledger.ingest(conflict)
        self.assertEqual(ledger.datasets()[0]['records'], [])

    def test_invalid_new_snapshot_identifies_the_previous_valid_row(self):
        path = self.write_json('usage.json', envelope([enterprise_item()]))
        old = self.read(path)['records'][0]['id']
        item = enterprise_item()
        item['usage']['total_tokens'] = -1
        self.write_json('usage.json', envelope([item]))
        result = self.read(path)
        self.assertIn(old, result['diagnostics'].get('rejected_record_ids', []))

    def test_duplicate_aggregate_keys_inside_a_snapshot_are_ambiguous(self):
        result = self.read(self.write_json('usage.json', envelope([enterprise_item(), enterprise_item()])))
        self.assertEqual(result['records'], [])
        self.assertTrue(result['warnings'])

    def test_partial_page_is_counted_but_never_claims_complete_export(self):
        page = dict(page=1, page_size=1, total=2, total_pages=2)
        result = self.read(self.write_json('usage.json', envelope([enterprise_item()], page)))
        self.assertEqual(result['records'][0]['total_tokens'], 10000)
        self.assertFalse(result['coverage']['snapshot_complete'])
        self.assertTrue(any('分页' in warning for warning in result['warnings']))

    def test_session_start_dates_are_identified_as_aggregate_dates(self):
        result = self.read(self.write_json('usage.json', envelope([enterprise_item()])))
        self.assertEqual(result['coverage'].get('granularity'), 'session_aggregate')
        self.assertEqual(result['coverage'].get('timestamp_basis'), 'record_start')
        self.assertTrue(any('跨日' in warning for warning in result['warnings']))

    def test_invalid_counters_and_disagreeing_total_are_not_coerced(self):
        for bad in [-1, True, 1.5, '100']:
            with self.subTest(bad=bad):
                item = enterprise_item()
                item['usage']['prompt_tokens'] = bad
                result = self.read(self.write_json('usage.json', envelope([item])))
                self.assertEqual(result['records'], [])
        item = enterprise_item()
        item['usage']['total_tokens'] = 11000
        result = self.read(self.write_json('usage.json', envelope([item])))
        self.assertEqual(result['records'], [])

    def test_undated_usage_is_retained_without_inventing_export_time(self):
        result = self.read(self.write_json('usage.json', envelope([enterprise_item(start_time='bad')])) )
        self.assertEqual(result['records'][0]['total_tokens'], 10000)
        self.assertIsNone(result['records'][0]['at'])
        self.assertFalse(result['coverage']['dates_complete'])

    def test_missing_session_identity_is_rejected(self):
        result = self.read(self.write_json('usage.json', envelope([enterprise_item(session='')])))
        self.assertEqual(result['records'], [])
        self.assertTrue(result['warnings'])

    def test_missing_path_and_malformed_file_return_explicit_warnings(self):
        result = self.read(self.root / 'missing.json')
        self.assertEqual(result['records'], [])
        self.assertTrue(result['warnings'])
        path = self.root / 'bad.json'
        path.write_text('{PRIVATE MALFORMED CONTENT', encoding='utf-8')
        result = self.read(path)
        self.assertEqual(result['records'], [])
        self.assertTrue(result['warnings'])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_sqlite_reads_only_structured_usage_without_mutating_database(self):
        path = self.database('usage.db', [{}])
        before = path.read_bytes()
        result = self.read(path)
        self.assertEqual(result['source'], 'trae_local_sqlite')
        self.assertEqual(result['records'][0].get('granularity'), 'turn')
        self.assertEqual(result['records'][0]['total_tokens'], 130)
        self.assertEqual(result['records'][0]['input_tokens'], 100)
        self.assertEqual(result['records'][0]['output_tokens'], 30)
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertFalse(result['coverage']['complete_history'])

    def test_sqlite_whole_turn_counters_replace_last_request_counts(self):
        counters = dict(prompt_tokens=30137, prompt_tokens_total=287918,
                        completion_tokens=635, completion_tokens_total=9386,
                        total_tokens=30772, cache_read_input_tokens=10000)
        result = self.read(self.database('usage.db', [dict(usage=counters)]))
        row = result['records'][0]
        self.assertEqual((row['input_tokens'], row['output_tokens'], row['total_tokens']), (287918, 9386, 297304))

    def test_sqlite_copies_use_latest_revision_without_losing_other_turns(self):
        self.database('one.db', [{}, dict(turn='turn-b')])
        self.database('two.db', [dict(updated=1780012360,
                                     usage=dict(prompt_tokens=20, completion_tokens=10, total_tokens=30))])
        result = self.read(self.root)
        self.assertEqual(sorted(row['total_tokens'] for row in result['records']), [30, 130])
        self.assertEqual(len(result['tasks']), 1)

    def test_sqlite_equal_revision_conflict_is_rejected(self):
        path = self.database('one.db', [{}])
        old = self.read(path)['records'][0]['id']
        self.database('two.db', [dict(usage=dict(prompt_tokens=20, completion_tokens=10, total_tokens=30))])
        result = self.read(self.root)
        self.assertEqual(result['records'], [])
        self.assertTrue(result['warnings'])
        self.assertIn(old, result['diagnostics'].get('rejected_record_ids', []))

    def test_invalid_sqlite_copy_does_not_leave_a_valid_looking_record_in_output(self):
        self.database('one.db', [{}])
        self.database('two.db', [dict(usage=dict(prompt_tokens=-1, completion_tokens=30, total_tokens=29))])
        result = self.read(self.root)
        self.assertEqual(result['records'], [])
        self.assertTrue(result['diagnostics']['rejected_record_ids'])

    def test_empty_export_is_explicitly_empty_not_a_measured_zero(self):
        result = self.read(self.write_json('empty.json', envelope([])))
        self.assertEqual(result['records'], [])
        self.assertTrue(any('没有可用' in warning for warning in result['warnings']))

    def test_sqlite_context_timestamp_is_milliseconds_and_not_cache_size(self):
        result = self.read(self.database('usage.db', [dict(context=dict(chat_start_time=1780012345000))]))
        self.assertEqual(result['records'][0]['at'], '2026-05-28T23:52:25+00:00')
        self.assertEqual(result['records'][0]['total_tokens'], 130)

    def test_sqlite_rejects_ambiguous_or_inconsistent_counter_scopes(self):
        rows = [dict(turn='one', usage=dict(prompt_tokens=100, completion_tokens=30,
                                          total_tokens=150, reasoning_tokens=20)),
                dict(turn='two', usage=dict(prompt_tokens=100, completion_tokens=30,
                                          total_tokens=130, prompt_tokens_total=99))]
        result = self.read(self.database('usage.db', rows))
        self.assertEqual(result['records'], [])
        self.assertTrue(result['warnings'])

    def test_encrypted_database_is_reported_without_attempting_key_discovery(self):
        path = self.root / 'database.db'
        path.write_bytes(b'not a sqlite header' + b'\0' * 4096)
        result = self.read(path)
        self.assertEqual(result['records'], [])
        self.assertTrue(any('加密' in warning for warning in result['warnings']))

    def test_plaintext_snapshot_with_wal_is_refused_instead_of_missing_committed_usage(self):
        path = self.database('usage.db', [{}])
        Path(str(path) + '-wal').write_bytes(b'pending or committed usage')
        result = self.read(path)
        self.assertEqual(result['records'], [])
        self.assertTrue(any('WAL' in warning for warning in result['warnings']))

    def test_wal_appearing_during_snapshot_read_invalidates_the_read(self):
        path = self.database('usage.db', [{}])
        connect = sqlite3.connect

        def writer_starts(*args, **kwargs):
            Path(str(path) + '-wal').write_bytes(b'committed usage after initial check')
            return connect(*args, **kwargs)

        with patch('token_summary.trae.sqlite3.connect', side_effect=writer_starts):
            result = self.read(path)
        self.assertEqual(result['records'], [])
        self.assertTrue(result['warnings'])

    def test_native_array_cache_and_csv_are_not_mislabelled_as_enterprise_exports(self):
        result = self.read(self.write_json('cache.json', [dict(
            session_id='session-a', usage_time=1780012345,
            extra_info=dict(input_token=8000, output_token=2000))]))
        self.assertEqual(result['records'], [])
        self.assertTrue(result['warnings'])
        csv = self.root / 'usage.csv'
        csv.write_text('Session ID,Token 消耗\nsession-a,10000\n', encoding='utf-8')
        self.assertEqual(self.read(csv)['records'], [])

    def test_sqlite_zero_usage_is_retained_as_explicit_correction(self):
        self.database('one.db', [{}])
        self.database('two.db', [dict(updated=1780012360,
                                     usage=dict(prompt_tokens=0, completion_tokens=0, total_tokens=0))])
        result = self.read(self.root)
        self.assertEqual(len(result['records']), 1)
        self.assertEqual(result['records'][0]['total_tokens'], 0)

    def test_aggregate_json_and_local_turns_are_not_combined(self):
        self.database('usage.db', [{}])
        self.write_json('usage.json', envelope([enterprise_item()]))
        result = self.read(self.root)
        self.assertEqual(result['records'], [])
        self.assertTrue(result['warnings'])


if __name__ == '__main__':
    unittest.main()
