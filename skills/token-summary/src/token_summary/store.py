"""Incremental private ledger. Source databases are always opened read-only."""

import fcntl
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .collector import PARSER_VERSION, UsageParser, open_rollout, timestamp_ms


def boundary_hash(path, offset):
    with path.open('rb') as handle:
        prefix = handle.read(min(4096, offset))
        handle.seek(max(0, offset - 4096))
        suffix = handle.read(min(4096, offset))
    return hashlib.sha256(prefix + suffix).hexdigest()


def default_home():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser()


def read_metadata(home):
    candidates = sorted(home.glob('state_*.sqlite'), key=lambda p: int(
        re.search(r'state_(\d+)', p.name).group(1)) if re.search(r'state_(\d+)', p.name) else -1,
        reverse=True)
    if not candidates:
        return {}, ['未找到 Codex 状态数据库；将仅从会话日志读取元数据。']
    db_path = candidates[0]
    result = {}
    with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True,
                                timeout=5)) as db:
        db.row_factory = sqlite3.Row
        columns = {r[1] for r in db.execute('PRAGMA table_info(threads)')}
        wanted = ['id', 'title', 'name', 'cwd', 'created_at', 'updated_at', 'created_at_ms',
                  'updated_at_ms', 'source', 'model', 'tokens_used', 'archived', 'rollout_path']
        selected = [c for c in wanted if c in columns]
        if 'id' not in selected:
            raise RuntimeError('不支持的 Codex 状态数据库结构：threads.id 缺失')
        for raw in db.execute('SELECT ' + ','.join(selected) + ' FROM threads'):
            row = dict(raw)
            source = row.get('source', '')
            try:
                parsed = json.loads(source) if isinstance(source, str) and source.startswith('{') else {}
            except ValueError:
                parsed = {}
            subagent = parsed.get('subagent', {})
            parent = (subagent.get('thread_spawn') or {}).get('parent_thread_id') if isinstance(subagent, dict) else None
            tid = row['id']
            result[tid] = dict(
                id=tid, title=row.get('name') or row.get('title') or '未命名任务 ' + tid[:8],
                project=row.get('cwd') or '(unknown)',
                created_ms=row.get('created_at_ms') or int(row.get('created_at') or 0) * 1000,
                updated_ms=row.get('updated_at_ms') or int(row.get('updated_at') or 0) * 1000,
                model=row.get('model') or 'unknown', parent_id=parent,
                is_subagent=int(bool(subagent)), archived=int(bool(row.get('archived'))),
                snapshot_tokens=max(0, int(row.get('tokens_used') or 0)),
                rollout_path=row.get('rollout_path') or '')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'thread_spawn_edges' in tables:
            for parent, child in db.execute('SELECT parent_thread_id,child_thread_id FROM thread_spawn_edges'):
                if child in result:
                    result[child]['parent_id'] = parent
                    result[child]['is_subagent'] = 1
    return result, []


class UsageStore:
    def __init__(self, codex_home=None, data_dir=None):
        self.home = (Path(codex_home) if codex_home is not None else default_home()).expanduser().resolve()
        self.data = Path(data_dir or os.environ.get('TOKEN_SUMMARY_DATA_DIR') or self.home / 'token-summary').expanduser().resolve()
        self.data.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = self.data / 'usage.sqlite3'
        with closing(self.connect()) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY, title TEXT, project TEXT, created_ms INTEGER,
                    updated_ms INTEGER, model TEXT, parent_id TEXT, is_subagent INTEGER DEFAULT 0,
                    archived INTEGER DEFAULT 0, snapshot_tokens INTEGER DEFAULT 0,
                    source_available INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, at_ms INTEGER NOT NULL,
                    model TEXT, kind TEXT, input_tokens INTEGER, cached_input_tokens INTEGER,
                    cache_write_input_tokens INTEGER, output_tokens INTEGER,
                    reasoning_output_tokens INTEGER, total_tokens INTEGER);
                CREATE INDEX IF NOT EXISTS events_at ON events(at_ms);
                CREATE INDEX IF NOT EXISTS events_thread ON events(thread_id);
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY, thread_id TEXT, size INTEGER, mtime_ns INTEGER,
                    inode INTEGER, byte_offset INTEGER, parser_state TEXT);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS runtime_intervals (
                    thread_id TEXT, turn_id TEXT, start_ms INTEGER, end_ms INTEGER,
                    status TEXT, reason TEXT, PRIMARY KEY(thread_id,turn_id));
            ''')
            if 'date_known' not in {r[1] for r in db.execute('PRAGMA table_info(events)')}:
                db.execute('ALTER TABLE events ADD COLUMN date_known INTEGER NOT NULL DEFAULT 1')
            db.commit()
        os.chmod(self.db_path, 0o600)

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA busy_timeout=10000')
        return db

    def _files(self):
        result = []
        for folder in [self.home / 'sessions', self.home / 'archived_sessions']:
            if not folder.is_dir():
                continue
            for path in folder.rglob('*.jsonl*'):
                if path.is_symlink() or not path.is_file():
                    continue
                if not (path.name.endswith('.jsonl') or path.name.endswith('.jsonl.zst')):
                    continue
                if not path.resolve().is_relative_to(folder.resolve()):
                    continue
                if path.name.endswith('.zst') and path.with_suffix('').exists():
                    continue  # Prefer the live uncompressed copy.
                result.append(path)
        return sorted(result)

    def sync(self, progress=None):
        started = time.monotonic()
        lock_path = self.data / 'sync.lock'
        with lock_path.open('a') as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return dict(status='busy', message='已有同步正在运行；当前查询使用上次完整提交的数据。')
            return self._sync_locked(started, progress)

    def _sync_locked(self, started, progress):
        metadata, warnings = read_metadata(self.home)
        files = self._files()
        basename_ids = {Path(m['rollout_path']).name.removesuffix('.zst'): tid
                        for tid, m in metadata.items() if m['rollout_path']}
        scanned = skipped = inserted = failed = 0
        reindexed = set()
        with closing(self.connect()) as db:
            db.execute('UPDATE threads SET source_available=0')
            for m in metadata.values():
                fields = [k for k in m if k != 'rollout_path']
                db.execute('INSERT INTO threads (' + ','.join(fields) + ') VALUES (' +
                           ','.join('?' for _ in fields) + ') ON CONFLICT(id) DO UPDATE SET ' +
                           ','.join(k + '=excluded.' + k for k in fields if k != 'id'),
                           [m[k] for k in fields])
            db.commit()
            for index, path in enumerate(files):
                try:
                    stat = path.stat()
                    cached = db.execute('SELECT * FROM files WHERE path=?', (str(path),)).fetchone()
                    cached_state = json.loads(cached['parser_state']) if cached else {}
                    compatible = cached_state.get('parser_version') == PARSER_VERSION
                    tid = basename_ids.get(path.name.removesuffix('.zst'))
                    if not tid and cached:
                        tid = cached['thread_id']
                    if not tid:
                        with open_rollout(path) as stream:
                            first = json.loads(stream.readline())
                        if first.get('type') != 'session_meta':
                            raise ValueError('日志缺少 session_meta')
                        m = first.get('payload') or {}
                        tid = m.get('id')
                        if not isinstance(tid, str) or not tid:
                            raise ValueError('日志缺少线程 ID')
                        created = timestamp_ms(m.get('timestamp') or first.get('timestamp'))
                        source = m.get('source') or {}
                        sub = source.get('subagent') or {} if isinstance(source, dict) else {}
                        parent = (sub.get('thread_spawn') or {}).get('parent_thread_id') if isinstance(sub, dict) else None
                        db.execute('INSERT OR IGNORE INTO threads '
                                   '(id,title,project,created_ms,updated_ms,model,parent_id,is_subagent,archived,snapshot_tokens) '
                                   'VALUES (?,?,?,?,?,?,?,?,?,0)',
                                   (tid, '未命名任务 ' + tid[:8], m.get('cwd') or '(unknown)',
                                    created, created, 'unknown', parent, int(bool(sub)),
                                    int('archived_sessions' in path.parts)))
                    db.execute('UPDATE threads SET source_available=1 WHERE id=?', (tid,))
                    if cached and compatible and cached['size'] == stat.st_size and cached['mtime_ns'] == stat.st_mtime_ns:
                        skipped += 1
                        db.commit()
                        continue
                    append = (cached and compatible and path.suffix != '.zst' and cached['inode'] == stat.st_ino
                              and (stat.st_size > cached['size'] or cached['byte_offset'] < cached['size'])
                              and cached['byte_offset'] <= stat.st_size
                              and cached_state.get('boundary_hash') == boundary_hash(path, cached['byte_offset']))
                    state = cached_state if append else {}
                    offset = cached['byte_offset'] if append else 0
                    parser = UsageParser(tid, metadata.get(tid, {}).get('created_ms', 0), state)
                    db.execute('SAVEPOINT file_scan')
                    if cached and not compatible and tid not in reindexed:
                        # Recompute outdated classifications only when a source is
                        # available. A failed parse rolls this deletion back.
                        db.execute('DELETE FROM events WHERE thread_id=?', (tid,))
                    new_events = 0
                    with open_rollout(path) as stream:
                        if offset:
                            stream.seek(offset)
                        while True:
                            line = stream.readline()
                            if not line:
                                break
                            if not line.endswith(b'\n'):
                                break  # Do not advance past an in-progress JSON record.
                            offset += len(line)
                            head = line[:1024]
                            if not any(t in head for t in [b'"session_meta"', b'"turn_context"',
                                                          b'"token_usage_record"', b'"token_count"']):
                                continue
                            try:
                                event = json.loads(line)
                            except (ValueError, UnicodeDecodeError):
                                parser.state['invalid_events'] += 1
                                continue
                            for row in parser.feed(event):
                                fields = list(row)
                                changed = db.execute('INSERT OR IGNORE INTO events (' + ','.join(fields) +
                                                     ') VALUES (' + ','.join('?' for _ in fields) + ')',
                                                     list(row.values())).rowcount
                                new_events += changed
                                if not changed and row['date_known']:
                                    # Migration can restore the timestamp without
                                    # creating a new request/cumulative increment.
                                    db.execute('UPDATE events SET at_ms=?,date_known=1 WHERE id=?',
                                               (row['at_ms'], row['id']))
                    parser.state['parser_version'] = PARSER_VERSION
                    if path.suffix != '.zst':
                        parser.state['boundary_hash'] = boundary_hash(path, offset)
                    db.execute('INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?)',
                               (str(path), tid, stat.st_size, stat.st_mtime_ns, stat.st_ino,
                                offset, json.dumps(parser.state)))
                    db.execute('RELEASE file_scan')
                    db.commit()
                    inserted += new_events
                    scanned += 1
                    reindexed.add(tid)
                except (OSError, ValueError, RuntimeError, sqlite3.Error, EOFError) as exc:
                    db.rollback()
                    failed += 1
                    warnings.append(path.name + ': ' + str(exc)[:200])
                if progress and (index % 20 == 0 or index + 1 == len(files)):
                    progress(index + 1, len(files))
            from .runtime import sync_runtime
            warnings.extend(sync_runtime(db, self.home))
            result = dict(status='complete' if not failed else 'partial', files_found=len(files),
                          files_scanned=scanned, files_unchanged=skipped, files_failed=failed,
                          new_events=inserted, warnings=warnings,
                          synced_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                          elapsed_seconds=round(time.monotonic() - started, 2))
            db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', ('last_sync', json.dumps(result)))
            db.commit()
        return result

    def status(self):
        with closing(self.connect()) as db:
            last = db.execute("SELECT value FROM settings WHERE key='last_sync'").fetchone()
            return dict(codex_home=str(self.home.resolve()), data_dir=str(self.data.resolve()),
                        source_exists=self.home.is_dir(),
                        threads=db.execute('SELECT COUNT(*) FROM threads').fetchone()[0],
                        events=db.execute('SELECT COUNT(*) FROM events').fetchone()[0],
                        last_sync=json.loads(last[0]) if last else None,
                        collection='on_query', network_access=False)

    def summary(self, **kwargs):
        from .report import summarize
        return summarize(self, **kwargs)

    def list_tasks(self, limit=50, offset=0, query='', **kwargs):
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
            raise ValueError('limit 必须为 1–100，offset 必须为非负整数')
        if not isinstance(query, str):
            raise ValueError('query 必须为字符串')
        summary = self.summary(top_n=None, **kwargs)
        tasks = summary.pop('top_tasks')
        if query:
            tasks = [t for t in tasks if query.casefold() in (t['title'] + ' ' + t['project']).casefold()]
        return dict(tasks=tasks[offset:offset + limit], total=len(tasks),
                    next_offset=offset + limit if offset + limit < len(tasks) else None,
                    period=summary['period'], coverage=summary['coverage'])
