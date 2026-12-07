import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / 'skills/token-summary'
sys.path.insert(0, str(PLUGIN / 'src'))
from token_summary.collector import UsageParser
from token_summary.store import UsageStore


def usage(i, o, cached=0, reasoning=0):
    return dict(input_tokens=i, output_tokens=o, cached_input_tokens=cached,
                reasoning_output_tokens=reasoning, cache_write_input_tokens=0,
                total_tokens=i + o)


def legacy(at, total, last=None):
    return dict(timestamp=at, type='event_msg', payload=dict(
        type='token_count', info=dict(total_token_usage=total,
                                     last_token_usage=last or total)))


def record(tid, rid, at, u):
    return dict(timestamp=at, type='token_usage_record', payload=dict(
        thread_id=tid, response_id=rid, usage=u))


def meta(tid, at='2026-11-01T00:00:00Z', **extra):
    return dict(timestamp=at, type='session_meta', payload=dict(
        id=tid, timestamp=at, cwd='/work/project', **extra))


class ParserTests(unittest.TestCase):
    def test_migrated_fork_skips_inherited_context_and_marks_unreliable_dates(self):
        p = UsageParser('019fffc1-c616-7471-b7c0-2e6a3eabe209')
        p.feed(meta(p.thread_id, '2026-08-14T10:11:57.099Z', forked_from_id='parent'))
        p.feed(dict(type='turn_context', payload=dict(turn_id='019fff81-5f80-7f32-b468-366c1115be15', model='m')))
        rows = p.feed(legacy('2026-08-14T10:11:57.233Z', usage(1000, 100)))
        rows += p.feed(legacy('2026-08-14T10:11:57.233Z', usage(2000, 200), usage(1000, 100)))
        p.feed(dict(type='turn_context', payload=dict(turn_id='019fffc1-c74c-7e41-bc66-c7d4e12f2030', model='m')))
        rows += p.feed(legacy('2026-08-14T10:11:57.233Z', usage(2050, 205), usage(50, 5)))
        self.assertEqual([r['total_tokens'] for r in rows], [55])
        self.assertEqual(rows[0]['date_known'], 0)
        self.assertEqual(p.state['inherited_baseline'], 2200)

    def test_bad_timestamp_does_not_advance_cumulative_baseline(self):
        p = UsageParser('a')
        rows = p.feed(legacy('2026-11-05T00:00:00Z', usage(100, 10)))
        rows += p.feed(legacy('invalid', usage(200, 20)))
        rows += p.feed(legacy('2026-11-05T00:01:00Z', usage(300, 30), usage(100, 10)))
        self.assertEqual(sum(r['total_tokens'] for r in rows), 330)

    def test_duplicate_cumulative_events_are_not_added_twice(self):
        p = UsageParser('a')
        rows = []
        for d in [legacy('2026-11-05T00:00:00Z', usage(100, 10, 50, 5)),
                  legacy('2026-11-05T00:00:01Z', usage(100, 10, 50, 5)),
                  legacy('2026-11-05T00:01:00Z', usage(250, 30, 150, 8), usage(150, 20, 100, 3))]:
            rows.extend(p.feed(d))
        self.assertEqual([r['total_tokens'] for r in rows], [110, 170])
        self.assertEqual(sum(r['cached_input_tokens'] for r in rows), 150)

    def test_new_records_replace_matching_notifications_after_legacy_prefix(self):
        p = UsageParser('a')
        rows = []
        for d in [legacy('2026-11-05T00:00:00Z', usage(100, 10)),
                  record('a', 'r2', '2026-11-05T00:01:00Z', usage(50, 5)),
                  legacy('2026-11-05T00:01:00Z', usage(150, 15), usage(50, 5)),
                  record('other', 'r3', '2026-11-05T00:02:00Z', usage(900, 90))]:
            rows.extend(p.feed(d))
        self.assertEqual(sum(r['total_tokens'] for r in rows), 165)

    def test_legacy_counter_reset_counts_last_request_and_reports_reset(self):
        p = UsageParser('a')
        rows = p.feed(legacy('2026-11-05T00:00:00Z', usage(100, 10)))
        rows += p.feed(legacy('2026-11-05T00:01:00Z', usage(20, 2)))
        self.assertEqual(sum(r['total_tokens'] for r in rows), 132)
        self.assertEqual(p.state['counter_resets'], 1)

    def test_fork_inherited_history_sets_baseline_without_charging_child(self):
        p = UsageParser('child', created_ms=1793836800000)
        p.feed(meta('child', '2026-11-05T00:00:00Z', forked_from_id='parent'))
        rows = p.feed(legacy('2026-11-04T23:00:00Z', usage(100, 10)))
        rows += p.feed(legacy('2026-11-05T00:01:00Z', usage(150, 15), usage(50, 5)))
        self.assertEqual([r['total_tokens'] for r in rows], [55])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / 'codex'
        self.home.mkdir()
        self.data = self.root / 'data'
        c = sqlite3.connect(self.home / 'state_5.sqlite')
        c.execute('CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT, name TEXT, cwd TEXT, '
                  'created_at INTEGER, updated_at INTEGER, source TEXT, model TEXT, '
                  'tokens_used INTEGER, archived INTEGER, rollout_path TEXT)')
        c.execute('CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT)')
        c.close()
        self.store = UsageStore(self.home, self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def thread(self, tid, rows, tokens=0, parent=None, title=None, compressed=False):
        p = self.home / 'sessions' / ('rollout-' + tid + '.jsonl')
        p.parent.mkdir(exist_ok=True)
        content = ''.join(json.dumps(r) + '\n' for r in [meta(tid)] + rows).encode()
        if compressed:
            from compression import zstd
            p = p.with_suffix('.jsonl.zst')
            p.write_bytes(zstd.compress(content))
        else:
            p.write_bytes(content)
        c = sqlite3.connect(self.home / 'state_5.sqlite')
        source = json.dumps({'subagent': {'thread_spawn': {'parent_thread_id': parent}}}) if parent else 'vscode'
        c.execute('INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                  (tid, title or tid, '', '/work/project', 1793491200, 1793910000,
                   source, 'model-a', tokens, 0, str(p).removesuffix('.zst')))
        if parent:
            c.execute('INSERT INTO thread_spawn_edges VALUES (?,?)', (parent, tid))
        c.commit()
        c.close()
        return p

    def test_sync_is_idempotent_including_duplicate_response_ids(self):
        r = record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10, 50, 5))
        self.thread('a', [r, r], tokens=110)
        self.store.sync()
        self.store.sync()
        s = self.store.summary(period='all', refresh=False)
        self.assertEqual(s['totals']['total_tokens'], 110)
        self.assertEqual(s['totals']['input_tokens'], 100)
        self.assertEqual(s['totals']['output_tokens'], 10)
        self.assertEqual(s['totals']['uncached_input_tokens'], 50)

    def test_parent_and_subagents_group_into_one_task(self):
        self.thread('a', [record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10))])
        self.thread('b', [record('b', 'r2', '2026-11-05T00:00:00Z', usage(50, 5))], parent='a')
        s = self.store.summary(period='all')
        self.assertEqual(s['totals']['total_tokens'], 165)
        self.assertEqual(s['inventory']['root_tasks'], 1)
        self.assertEqual(s['inventory']['subagent_threads'], 1)
        self.assertEqual(s['top_tasks'][0]['total_tokens'], 165)
        self.assertEqual(s['top_tasks'][0]['title'], 'a')

    def test_date_filter_uses_usage_timestamp_and_shanghai_midnight(self):
        self.thread('a', [record('a', 'r1', '2026-11-04T15:59:59Z', usage(100, 10)),
                          record('a', 'r2', '2026-11-04T16:00:00Z', usage(50, 5))])
        s = self.store.summary(period='custom', start_date='2026-11-05', end_date='2026-11-05')
        self.assertEqual(s['totals']['total_tokens'], 55)
        self.assertEqual(s['daily'][0]['date'], '2026-11-05')

    def test_compressed_history_is_included(self):
        self.thread('a', [legacy('2026-11-05T00:00:00Z', usage(100, 10))], compressed=True)
        self.assertEqual(self.store.summary(period='all')['totals']['total_tokens'], 110)

    def test_partial_line_is_retried_after_append(self):
        p = self.thread('a', [])
        line = json.dumps(record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10))) + '\n'
        with p.open('ab') as f:
            f.write(line[:35].encode())
        self.store.sync()
        with p.open('ab') as f:
            f.write(line[35:].encode())
        self.store.sync()
        self.assertEqual(self.store.summary(period='all', refresh=False)['totals']['total_tokens'], 110)

    def test_missing_history_is_undated_and_excluded_from_date_filter(self):
        p = self.thread('a', [], tokens=500)
        p.unlink()
        all_time = self.store.summary(period='all')
        today = self.store.summary(period='custom', start_date='2026-11-05', end_date='2026-11-05')
        self.assertEqual(all_time['totals']['total_tokens'], 500)
        self.assertEqual(all_time['coverage']['undated_tokens'], 500)
        self.assertEqual(today['totals']['total_tokens'], 0)
        self.assertEqual(today['coverage']['undated_tokens_excluded'], 500)

    def test_archived_moved_file_does_not_duplicate_usage(self):
        p = self.thread('a', [legacy('2026-11-05T00:00:00Z', usage(100, 10))])
        self.store.sync()
        archive = self.home / 'archived_sessions'
        archive.mkdir()
        p.rename(archive / p.name)
        self.store.sync()
        self.assertEqual(self.store.summary(period='all', refresh=False)['totals']['total_tokens'], 110)

    def test_retains_ledger_after_source_disappears(self):
        p = self.thread('a', [record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10))])
        self.store.sync()
        p.unlink()
        self.assertEqual(self.store.summary(period='all')['totals']['total_tokens'], 110)

    def test_same_size_rewrite_is_rescanned(self):
        p = self.thread('a', [record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10))])
        self.store.sync()
        p.write_text(p.read_text().replace('r1', 'r2'))
        self.assertEqual(self.store.sync()['new_events'], 1)

    def test_retimestamped_legacy_event_is_not_counted_again(self):
        p = self.thread('a', [legacy('2026-11-05T00:00:00Z', usage(100, 10))])
        self.store.sync()
        p.write_text(p.read_text().replace('00:00:00Z', '00:00:01Z'))
        self.store.sync()
        self.assertEqual(self.store.summary(period='all',refresh=False)['totals']['total_tokens'], 110)

    def test_subagent_snapshot_without_provenance_is_not_added(self):
        self.thread('a', [])
        p = self.thread('b', [], tokens=9000, parent='a')
        p.unlink()
        s = self.store.summary(period='all')
        self.assertEqual(s['totals']['total_tokens'], 0)
        self.assertEqual(s['coverage']['unverified_snapshot_tokens'], 9000)

    def test_legacy_parser_version_is_reindexed_even_with_unchanged_file(self):
        self.thread('a', [record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10))])
        self.store.sync()
        with closing(self.store.connect()) as db, db:
            db.execute("UPDATE files SET parser_state='{}'")
            db.execute('UPDATE events SET total_tokens=999')
        self.store.sync()
        self.assertEqual(self.store.summary(period='all',refresh=False)['totals']['total_tokens'], 110)

    def test_invalid_date_range_and_timezone_are_rejected(self):
        for kwargs in [dict(period='custom', start_date='2026-11-06', end_date='2026-11-05'),
                       dict(period='today', timezone='Bad/Zone')]:
            with self.assertRaises(ValueError):
                self.store.summary(**kwargs)


if __name__ == '__main__':
    unittest.main()
