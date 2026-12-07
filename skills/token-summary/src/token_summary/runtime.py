"""Read finished task intervals without treating wall-clock gaps as user activity."""
import json
import re
import sqlite3
from contextlib import closing


def sync_runtime(db, home):
    paths = sorted((p for p in home.glob('thread_history_*.sqlite')
                    if re.fullmatch(r'thread_history_\d+\.sqlite', p.name)),
                   key=lambda p: int(re.search(r'_(\d+)\.sqlite$', p.name).group(1)), reverse=True)
    status = dict(source_available=bool(paths), source_read=False)
    warnings = []
    if paths:
        try:
            created = {r[0]: r[1] for r in db.execute('SELECT id,created_ms FROM threads')}
            with closing(sqlite3.connect(paths[0].resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as src:
                for tid, turn, state, start, end, duration in src.execute(
                        'SELECT thread_id,turn_id,status,started_at,completed_at,duration_ms FROM thread_turns'):
                    if tid not in created or not turn:
                        continue
                    reason = 'valid'
                    if state not in ('completed', 'failed', 'interrupted') or end is None:
                        reason = 'unfinished'
                    elif any(type(v) is not int for v in (start, end, duration)):
                        reason = 'inconsistent'
                    elif start * 1000 + 2000 < (created[tid] or 0):
                        reason = 'inherited'
                    elif duration <= 0 or start <= 0 or end < start or abs((end - start) * 1000 - duration) > 2000:
                        reason = 'inconsistent'
                    begin = start * 1000 if reason == 'valid' else None
                    finish = begin + duration if reason == 'valid' else None
                    db.execute('INSERT OR REPLACE INTO runtime_intervals VALUES (?,?,?,?,?,?)',
                               (tid, turn, begin, finish, state, reason))
            status['source_read'] = True
        except (OSError, sqlite3.Error, ValueError) as exc:
            warnings.append('任务时长索引未能完整读取，使用已缓存区间：' + str(exc)[:180])
    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', ('runtime_sync', json.dumps(status)))
    return warnings


def runtime_summary(db):
    intervals, counts, threads = [], {}, set()
    for tid, begin, finish, reason in db.execute(
            'SELECT thread_id,start_ms,end_ms,reason FROM runtime_intervals'):
        counts[reason] = counts.get(reason, 0) + 1
        if reason == 'valid':
            intervals.append((begin, finish))
            threads.add(tid)
    merged = []
    for begin, finish in sorted(intervals):
        if merged and begin <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], finish)
        else:
            merged.append([begin, finish])
    raw = db.execute("SELECT value FROM settings WHERE key='runtime_sync'").fetchone()
    status = json.loads(raw[0]) if raw else dict(source_available=False, source_read=False)
    known_threads = db.execute('SELECT COUNT(*) FROM threads').fetchone()[0]
    return dict(total_ms=sum(b - a for a, b in merged) if intervals else None,
                valid_intervals=counts.get('valid', 0),
                unfinished_intervals=counts.get('unfinished', 0),
                inconsistent_intervals=counts.get('inconsistent', 0),
                inherited_intervals=counts.get('inherited', 0),
                covered_threads=len(threads), threads_without_valid_time=known_threads - len(threads),
                **status,
                methodology='已结束任务的可核实运行区间取并集；包含运行期间的等待，不等于人工操作时长。未结束、继承及时间矛盾的区间不计。')
