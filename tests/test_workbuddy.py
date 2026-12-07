import importlib
import importlib.util
import hashlib
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from unittest.mock import patch

import test_usage  # Add the plugin's src directory to sys.path.


def call(identity='row-1', response='response-1', session='session-1', **changes):
    row = {
        'id': identity, 'sessionId': session, 'timestamp': 1793491200000,
        'type': 'message', 'role': 'assistant', 'status': 'completed',
        'content': [{'type': 'output_text', 'text': 'PRIVATE BODY'}],
        'providerData': {
            'messageId': response, 'conversationRequestId': 'turn-1',
            'traceId': 'trace-1', 'model': 'fixture-model',
            'usage': {'requests': 1, 'inputTokens': 100, 'outputTokens': 20,
                      'totalTokens': 120,
                      'inputTokensDetails': [{'cached_tokens': 60}],
                      'outputTokensDetails': [{'reasoning_tokens': 5}]},
        },
    }
    row.update(changes)
    return row


def stable_key(kind, value):
    return 'workbuddy:' + kind + ':' + hashlib.sha256(value.encode('utf-8')).hexdigest()


class WorkBuddyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / '.workbuddy'
        self.projects = self.home / 'projects'

    def tearDown(self):
        self.tmp.cleanup()

    def transcript(self, rows, relative='workspace/session-1.jsonl', home=None):
        target = (home or self.home) / 'projects' / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        return target

    def read(self, path=None, auto=False):
        spec = importlib.util.find_spec('token_summary.workbuddy')
        self.assertIsNotNone(spec, 'The WorkBuddy native transcript adapter is missing')
        reader = importlib.import_module('token_summary.workbuddy').read_workbuddy
        return reader(None if auto else path or self.home)

    def test_normalized_and_raw_usage_count_once_without_adding_cache_or_reasoning(self):
        row = call()
        row['providerData']['rawUsage'] = {
            'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
            'prompt_cache_hit_tokens': 60, 'completion_thinking_tokens': 5,
            'credit': 7.5,
        }
        self.transcript([row])
        result = self.read()
        self.assertEqual(result['platform'], 'workbuddy')
        self.assertEqual(result['source'], 'workbuddy_transcript')
        self.assertEqual(len(result['records']), 1)
        record = result['records'][0]
        self.assertEqual((record['total_tokens'], record['input_tokens'], record['output_tokens']),
                         (120, 100, 20))
        self.assertEqual(record['at'], '2026-11-01T00:00:00+00:00')
        self.assertEqual(record['model'], 'fixture-model')
        serialized = json.dumps(result)
        self.assertNotIn('PRIVATE BODY', serialized)
        self.assertNotIn(str(self.root), serialized)
        self.assertFalse(result['coverage']['complete_history'])

    def test_old_snake_case_and_function_calls_are_real_usage(self):
        rows = []
        for n, location in enumerate(['usage', 'rawUsage', 'message']):
            row = call('old-' + str(n), None, type='function_call')
            row.pop('status')
            row['providerData'].pop('usage')
            usage = {'input_tokens': 40, 'output_tokens': 3}
            if location == 'message':
                row['message'] = {'usage': usage}
            else:
                row['providerData'][location] = usage
            rows.append(row)
        self.transcript(rows)
        self.assertEqual([r['total_tokens'] for r in self.read()['records']], [43, 43, 43])

    def test_dedup_uses_responses_not_the_shared_conversation_request_id(self):
        first = call()
        duplicate = call(identity='second-tool-of-same-response', type='function_call')
        second = call('row-2', 'response-2', timestamp=1793491201000)
        self.transcript([first, first, duplicate, second])
        result = self.read()
        self.assertEqual(sum(r['total_tokens'] for r in result['records']), 240)
        self.assertEqual(len({r['id'] for r in result['records']}), 2)
        self.assertEqual(result['diagnostics']['duplicate_records'], 2)

    def test_event_alias_merges_copies_with_and_without_response_identity(self):
        event_only = call(response=None)
        complete = call()
        aliases = sorted([stable_key('event', 'row-1'), stable_key('response', 'response-1')])
        for rows in ([event_only, complete], [complete, event_only]):
            with self.subTest(first_has_response=rows[0]['providerData']['messageId'] is not None):
                self.transcript(rows)
                result = self.read()
                self.assertEqual(len(result['records']), 1)
                record = result['records'][0]
                self.assertEqual(record['total_tokens'], 120)
                self.assertEqual(record['id'], stable_key('response', 'response-1'))
                self.assertEqual(record.get('aliases'), aliases)

    def test_response_alias_keeps_all_proven_tool_event_identities(self):
        self.transcript([call(), call('second-tool', 'response-1'),
                         call('second-tool', None)])
        result = self.read()
        self.assertEqual(len(result['records']), 1)
        self.assertEqual(result['records'][0]['total_tokens'], 120)
        self.assertEqual(result['records'][0].get('aliases'), sorted([
            stable_key('event', 'row-1'), stable_key('event', 'second-tool'),
            stable_key('response', 'response-1'),
        ]))

    def test_one_event_cannot_alias_two_different_model_responses(self):
        self.transcript([call(), call(response='response-2')])
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['rejected_record_ids'], sorted([
            stable_key('event', 'row-1'), stable_key('response', 'response-1'),
            stable_key('response', 'response-2'),
        ]))

    def test_invalid_event_only_copy_quarantines_its_response_alias(self):
        invalid = call(response=None)
        invalid['providerData']['usage']['inputTokens'] = -1
        self.transcript([call(), invalid])
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['rejected_record_ids'], sorted([
            stable_key('event', 'row-1'), stable_key('response', 'response-1'),
        ]))

    def test_copied_history_is_quarantined_when_original_task_cannot_be_proved(self):
        parent = self.transcript([call()], 'workspace/a-parent.jsonl')
        record_id = self.read()['records'][0]['id']
        child_row = call(session='child')
        self.transcript([child_row], 'workspace/z-child.jsonl')
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['unattributed_copy_records'], 1)
        self.assertEqual(result['diagnostics']['rejected_record_ids'],
                         sorted([record_id, stable_key('event', 'row-1')]))
        parent.unlink()
        self.assertEqual(self.read()['records'][0]['id'], record_id)

    def test_response_id_collision_without_copy_evidence_is_excluded(self):
        self.transcript([call()])
        self.transcript([call('other-row', 'response-1', 'other-session',
                              timestamp=1793491210000)], 'workspace/other.jsonl')
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['conflicting_records'], 2)

    def test_conflicting_completed_usage_is_not_resolved_by_taking_maximum(self):
        a = call()
        b = call(identity='duplicate')
        b['providerData']['usage']['inputTokens'] = 200
        b['providerData']['usage']['totalTokens'] = 220
        self.transcript([a, b])
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['conflicting_records'], 2)
        self.assertEqual(result['diagnostics']['rejected_record_ids'], sorted([
            stable_key('event', 'row-1'), stable_key('event', 'duplicate'),
            stable_key('response', 'response-1'),
        ]))

    def test_missing_or_naive_timestamps_remain_undated(self):
        self.transcript([call('a', 'a', timestamp=None),
                         call('b', 'b', timestamp='2026-11-01T08:00:00'),
                         call('c', 'c', timestamp='2026-11-01T08:00:00+08:00')])
        result = self.read()
        self.assertEqual(sum(r['at'] is None for r in result['records']), 2)
        self.assertEqual({r['at'] for r in result['records'] if r['at']},
                         {'2026-11-01T00:00:00+00:00'})
        self.assertEqual(result['diagnostics']['undated_records'], 2)

    def test_date_quality_preserves_duplicate_timestamp_ambiguity(self):
        cases = [
            ([call()], 'known', '2026-11-01T00:00:00+00:00'),
            ([call(timestamp=None)], 'unknown', None),
            ([call(), call()], 'known', '2026-11-01T00:00:00+00:00'),
            ([call(), call(timestamp=None)], 'ambiguous', None),
            ([call(timestamp=None), call(timestamp=None)], 'ambiguous', None),
            ([call(), call(timestamp=1793491201000)], 'ambiguous', None),
        ]
        for rows, quality, at in cases:
            with self.subTest(quality=quality, timestamps=[row['timestamp'] for row in rows]):
                self.transcript(rows)
                result = self.read()
                self.assertEqual(len(result['records']), 1)
                self.assertEqual(result['records'][0].get('date_quality'), quality)
                self.assertEqual(result['records'][0]['at'], at)

    def test_invalid_counters_are_rejected_instead_of_coerced(self):
        bad_values = [-1, True, 1.5, '100', 2**63, None]
        rows = []
        for n, value in enumerate(bad_values):
            row = call(str(n), str(n))
            row['providerData']['usage']['inputTokens'] = value
            rows.append(row)
        invalid_detail = call('detail', 'detail')
        invalid_detail['providerData']['usage']['inputTokensDetails'][0]['cached_tokens'] = -1
        mismatch = call('mismatch', 'mismatch')
        mismatch['providerData']['usage']['totalTokens'] = 7
        rows.extend([invalid_detail, mismatch])
        self.transcript(rows)
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['invalid_usage_records'], 8)

    def test_cache_and_reasoning_subsets_cannot_exceed_inclusive_counts(self):
        replacements = [
            {'inputTokensDetails': [{'cached_tokens': 999999}]},
            {'inputTokensDetails': [{'cached_tokens': 60}, {'cached_tokens': 60}]},
            {'cached_tokens': 101},
            {'outputTokensDetails': [{'reasoning_tokens': 21}]},
            {'reasoning_tokens': 21},
        ]
        for replacement in replacements:
            with self.subTest(replacement=replacement):
                row = call()
                row['providerData']['usage'].update(replacement)
                self.transcript([row])
                result = self.read()
                self.assertEqual(result['records'], [])
                self.assertEqual(result['diagnostics']['invalid_usage_records'], 1)
        boundary = call()
        boundary['providerData']['usage']['inputTokensDetails'] = [{'cached_tokens': 100}]
        boundary['providerData']['usage']['outputTokensDetails'] = [{'reasoning_tokens': 20}]
        self.transcript([boundary])
        self.assertEqual(self.read()['records'][0]['total_tokens'], 120)

    def test_raw_usage_cache_subset_is_validated_against_its_input(self):
        row = call()
        row['providerData']['rawUsage'] = {
            'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
            'prompt_cache_hit_tokens': 101,
        }
        self.transcript([row])
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['invalid_usage_records'], 1)

    def test_usage_representation_disagreement_is_reported(self):
        row = call()
        row['message'] = {'usage': {'input_tokens': 30, 'output_tokens': 4, 'total_tokens': 34}}
        self.transcript([row])
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['invalid_usage_records'], 1)

    def test_ambiguous_cache_semantics_are_not_guessed(self):
        row = call()
        row['providerData']['usage'] = {
            'input_tokens': 100, 'output_tokens': 20, 'cache_read_input_tokens': 60,
        }
        self.transcript([row])
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['unknown_usage_records'], 1)

    def test_missing_identity_and_unknown_fork_metadata_are_not_guessed(self):
        no_id = call(None, None)
        fork = call('fork', 'fork', forkedFrom={'unverifiedField': 'parent'})
        self.transcript([no_id, fork])
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['missing_identity_records'], 1)
        self.assertEqual(result['diagnostics']['unsupported_records'], 1)

    def test_session_level_fork_metadata_quarantines_the_file(self):
        self.transcript([call(), {'type': 'session-meta', 'sessionId': 'session-1',
                                  'forkedFrom': {'sessionId': 'unknown-origin'}}])
        result = self.read()
        self.assertEqual(result['records'], [])
        self.assertEqual(result['diagnostics']['unknown_fork_files'], 1)
        self.assertEqual(result['diagnostics']['rejected_record_ids'], sorted([
            stable_key('event', 'row-1'), stable_key('response', 'response-1'),
        ]))

    def test_same_session_migration_and_legacy_record_copies_are_deduplicated(self):
        legacy = call('legacy-row', None)
        self.transcript([legacy, legacy])
        other = self.root / '.workbuddy-ai'
        self.transcript([legacy], home=other)
        with patch('pathlib.Path.home', return_value=self.root):
            result = self.read(auto=True)
        self.assertEqual(len(result['records']), 1)
        self.assertEqual(result['records'][0]['total_tokens'], 120)
        self.assertEqual(result['diagnostics']['duplicate_records'], 2)

    def test_user_context_and_incomplete_responses_never_become_usage(self):
        rows = [call('user', 'user', role='user'),
                call('context', 'context', type='context_usage'),
                call('stream', 'stream', status='incomplete'),
                call('real', 'real')]
        self.transcript(rows)
        self.assertEqual([r['total_tokens'] for r in self.read()['records']], [120])

    def test_sqlite_context_watermark_is_ignored_but_title_is_read(self):
        self.home.mkdir(parents=True)
        db = self.home / 'workbuddy.db'
        with closing(sqlite3.connect(db)) as connection:
            connection.execute('CREATE TABLE sessions (id TEXT, title TEXT, custom_title TEXT, created_at INTEGER)')
            connection.execute('INSERT INTO sessions VALUES (?, ?, ?, ?)',
                               ('session-1', 'AI title', 'Renamed task', 1700000000000))
            connection.execute('CREATE TABLE session_usage (session_id TEXT, used INTEGER, size INTEGER, credit_json TEXT)')
            connection.execute('INSERT INTO session_usage VALUES (?, ?, ?, ?)',
                               ('session-1', 9000000, 10000000, '{"turn-1":10}'))
            connection.commit()
        original = db.read_bytes()
        self.assertEqual(self.read()['records'], [])
        self.transcript([call(timestamp=None)])
        result = self.read()
        self.assertEqual(result['records'][0]['total_tokens'], 120)
        self.assertIsNone(result['records'][0]['at'])
        self.assertEqual(result['tasks'][0]['title'], 'Renamed task')
        self.assertEqual(db.read_bytes(), original)

    def test_wal_metadata_read_cannot_create_files_in_the_source_directory(self):
        self.transcript([call()])
        source = self.root / 'writer.db'
        with closing(sqlite3.connect(source)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('CREATE TABLE sessions (id TEXT, title TEXT)')
            writer.execute('INSERT INTO sessions VALUES (?, ?)', ('session-1', 'Pending title'))
            writer.commit()
            db = self.home / 'workbuddy.db'
            shutil.copyfile(source, db)
            shutil.copyfile(str(source) + '-wal', str(db) + '-wal')
            before = {p.name: p.read_bytes() for p in self.home.glob('workbuddy.db*')}
            result = self.read()
            after = {p.name: p.read_bytes() for p in self.home.glob('workbuddy.db*')}
        self.assertEqual(after, before)
        self.assertEqual(result['records'][0]['total_tokens'], 120)
        self.assertEqual(result['diagnostics']['metadata_errors'], 1)

    def test_titles_use_metadata_and_never_prompt_body(self):
        self.transcript([{'type': 'ai-title', 'aiTitle': 'AI name', 'sessionId': 'session-1'},
                         {'type': 'custom-title', 'customTitle': 'Custom name', 'sessionId': 'session-1'},
                         call()])
        self.assertEqual(self.read()['tasks'][0]['title'], 'Custom name')

    def test_trace_totals_are_not_added_to_transcript_usage(self):
        trace = self.home / 'traces/1/trace_1.json'
        trace.parent.mkdir(parents=True)
        trace.write_text(json.dumps({'trace': {'traceId': 'trace-1', 'totalTokens': 99999}}))
        self.assertEqual(self.read()['records'], [])
        self.transcript([call()])
        self.assertEqual(sum(r['total_tokens'] for r in self.read()['records']), 120)

    def test_both_default_roots_are_scanned_without_credentials(self):
        self.transcript([call()])
        other = self.root / '.workbuddy-ai'
        self.transcript([call('b', 'b', 'b')], 'workspace/b.jsonl', home=other)
        (self.home / 'credentials.json').write_text('THIS IS NOT JSON AND MUST NOT BE PARSED')
        with patch('pathlib.Path.home', return_value=self.root):
            result = self.read(auto=True)
        self.assertEqual(len(result['records']), 2)
        self.assertEqual(result['diagnostics']['files_scanned'], 2)

    def test_absent_installation_is_empty_with_explicit_coverage(self):
        with patch('pathlib.Path.home', return_value=self.root):
            result = self.read(auto=True)
        self.assertEqual(result['records'], [])
        self.assertFalse(result['coverage']['source_available'])
        self.assertTrue(any('未找到' in message for message in result['warnings']))

    def test_partial_and_malformed_lines_do_not_hide_other_usage(self):
        target = self.transcript([call()])
        second = json.dumps(call('b', 'b'))
        with target.open('a') as stream:
            stream.write('not json\n' + second[:40])
        result = self.read()
        self.assertEqual(len(result['records']), 1)
        self.assertEqual(result['diagnostics']['malformed_lines'], 2)
        with target.open('a') as stream:
            stream.write(second[40:] + '\n')
        self.assertEqual(len(self.read()['records']), 2)

    def test_subagent_files_are_counted_but_external_symlinks_are_not_followed(self):
        self.transcript([call()])
        self.transcript([call('child', 'child', 'child')],
                        'workspace/session-1/subagents/agent-1.jsonl')
        secret = self.root / 'secret.jsonl'
        secret.write_text(json.dumps(call('secret', 'secret')) + '\n')
        (self.projects / 'workspace/linked.jsonl').symlink_to(secret)
        result = self.read()
        self.assertEqual(len(result['records']), 2)
        self.assertEqual(result['diagnostics']['skipped_symlinks'], 1)
        self.assertNotIn('secret', json.dumps(result))

    def test_subagent_tasks_are_marked_without_guessing_the_parent(self):
        self.transcript([call()])
        self.transcript([call('child', 'child', 'child-session')],
                        'workspace/directory-is-not-proven-parent/subagents/agent-1.jsonl')
        result = self.read()
        tasks = {task['id']: task for task in result['tasks']}
        self.assertTrue(tasks['child-session'].get('is_agent'))
        self.assertFalse(tasks['session-1'].get('is_agent'))
        self.assertNotIn('parent_id', tasks['child-session'])
        self.assertEqual(sum(row['total_tokens'] for row in result['records']), 240)

    def test_any_subagent_path_marks_the_session_even_with_a_root_copy(self):
        self.transcript([call()])
        self.transcript([call()], 'workspace/other/subagents/agent-1.jsonl')
        result = self.read()
        self.assertEqual(len(result['records']), 1)
        self.assertTrue(result['tasks'][0].get('is_agent'))

    def test_explicit_transcript_and_projects_paths_share_record_identity(self):
        target = self.transcript([call()])
        home_record = self.read()['records'][0]
        self.assertEqual(self.read(target)['records'][0], home_record)
        self.assertEqual(self.read(self.projects)['records'][0], home_record)


if __name__ == '__main__':
    unittest.main()
