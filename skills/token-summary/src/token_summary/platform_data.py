"""Private, idempotent ledger for measured third-party records, never account totals."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

PLATFORMS = ('codex', 'workbuddy', 'trae', 'cursor')


def identity(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or any(ord(c) < 32 for c in value):
        raise ValueError(f'{label} 必须是非空标识')
    return value


def normalize_record(row):
    if not isinstance(row, dict):
        raise ValueError('用量记录必须是对象')
    result = {k: identity(row.get(k), k) for k in ('id', 'task_id')}
    for field in ('total_tokens', 'input_tokens', 'output_tokens'):
        value = row.get(field)
        if value is None and field != 'total_tokens':
            continue
        if type(value) is not int or not 0 <= value <= 9223372036854775807:
            raise ValueError('Token 必须是非负整数，不接受积分或缩写数字')
        result[field] = value
    at = row.get('at')
    if at is not None:
        try:
            instant = datetime.fromisoformat(at.replace('Z', '+00:00'))
            if instant.tzinfo is None or instant.utcoffset() is None:
                raise ValueError()
            at = instant.astimezone(timezone.utc).isoformat()
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError('记录时间必须包含明确时区；未知时间请使用 null') from exc
    result['at'] = at
    result['model'] = str(row.get('model') or 'unknown')[:200]
    granularity = row.get('granularity', 'request')
    if granularity not in ('request', 'turn', 'session_snapshot'):
        raise ValueError('未知用量粒度')
    result['granularity'] = granularity
    aliases = row.get('aliases', [])
    if not isinstance(aliases, list) or len(aliases) > 32:
        raise ValueError('请求别名格式无效')
    result['aliases'] = sorted({result['id'], *(identity(a, 'record alias') for a in aliases)})
    quality = row.get('date_quality', 'known' if at else 'unknown')
    if quality not in ('known','unknown','ambiguous'):
        raise ValueError('日期可信度无效')
    result['date_quality'] = quality
    if quality == 'ambiguous':
        result['at'] = None
    if 'task_known' in row:
        if type(row['task_known']) is not bool:
            raise ValueError('task_known 必须为布尔值')
        result['task_known'] = row['task_known']
    if 'snapshot_id' in row:
        result['snapshot_id'] = identity(row['snapshot_id'], 'snapshot_id')
    return result


class PlatformLedger:
    def __init__(self, data_dir):
        self.data = Path(data_dir).expanduser().resolve()
        self.data.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.data / 'platform-usage.sqlite3'
        with closing(self.connect()) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS sources (
                    platform TEXT, account TEXT, source TEXT, warnings TEXT, imported_at TEXT,
                    PRIMARY KEY(platform,account));
                CREATE TABLE IF NOT EXISTS records (
                    platform TEXT, account TEXT, id TEXT, data TEXT,
                    PRIMARY KEY(platform,account,id));
                CREATE TABLE IF NOT EXISTS tasks (
                    platform TEXT, account TEXT, id TEXT, title TEXT,
                    PRIMARY KEY(platform,account,id));
                CREATE TABLE IF NOT EXISTS candidates (
                    year INTEGER, key TEXT, PRIMARY KEY(year,key));
                CREATE TABLE IF NOT EXISTS selections (
                    year INTEGER PRIMARY KEY, key TEXT, public_title TEXT);
                CREATE TABLE IF NOT EXISTS quarantined (
                    platform TEXT, account TEXT, id TEXT, PRIMARY KEY(platform,account,id));
                CREATE TABLE IF NOT EXISTS aliases (
                    platform TEXT, account TEXT, alias TEXT, record_id TEXT,
                    PRIMARY KEY(platform,account,alias));
                CREATE INDEX IF NOT EXISTS aliases_identity ON aliases(platform,alias);
                CREATE INDEX IF NOT EXISTS records_identity ON records(platform,id);
                CREATE TABLE IF NOT EXISTS quarantined_tasks (
                    platform TEXT, account TEXT, id TEXT, PRIMARY KEY(platform,account,id));
                CREATE TABLE IF NOT EXISTS cursor_snapshots (
                    account TEXT, id TEXT, start TEXT, end TEXT, undated INTEGER, principal TEXT,
                    PRIMARY KEY(account,id));
            ''')
            db.execute('BEGIN IMMEDIATE')
            if 'metadata' not in {r[1] for r in db.execute('PRAGMA table_info(tasks)')}:
                db.execute("ALTER TABLE tasks ADD COLUMN metadata TEXT DEFAULT '{}'")
            db.commit()
        os.chmod(self.path, 0o600)

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def ingest(self, dataset, account='default'):
        platform = dataset.get('platform')
        if platform not in ('workbuddy', 'trae', 'cursor'):
            raise ValueError('仅支持 WorkBuddy / TRAE / Cursor 数据导入；Codex 使用现有账号与本机读取器')
        account = identity(account, 'account')
        source = identity(dataset.get('source'), 'source')
        records = [normalize_record(r) for r in dataset.get('records', [])]
        tasks = [(identity(t.get('id'), 'task id'), str(t.get('title') or '未命名任务')[:500],
                  json.dumps(dict(is_agent=t.get('is_agent') is True)))
                 for t in dataset.get('tasks', [])]
        warnings = [str(w)[:500] for w in dataset.get('warnings', [])]
        rejected = [identity(k, 'rejected record id') for k in
                    dataset.get('diagnostics', {}).get('rejected_record_ids', [])]
        rejected_tasks = [identity(k, 'rejected task id') for k in
                          dataset.get('diagnostics', {}).get('rejected_task_ids', [])]
        inserted = 0
        quarantined = 0
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')  # Serialize checks with writes, including first import.

            def quarantine(ids):
                expanded = set(ids)
                for rid in list(expanded):
                    matched = db.execute('SELECT record_id FROM aliases WHERE platform=? AND account=? AND alias=?',
                                         (platform,account,rid)).fetchone()
                    if matched:
                        expanded.add(matched[0])
                for rid in list(expanded):
                    expanded.update(r[0] for r in db.execute(
                        'SELECT alias FROM aliases WHERE platform=? AND account=? AND record_id=?', (platform,account,rid)))
                for rid in expanded:
                    db.execute('INSERT OR IGNORE INTO quarantined VALUES (?,?,?)', (platform,account,rid))
                    db.execute('DELETE FROM records WHERE platform=? AND account=? AND id=?', (platform,account,rid))
            previous = db.execute('SELECT source FROM sources WHERE platform=? AND account=?',
                                  (platform, account)).fetchone()
            if previous and previous[0] != source:
                raise ValueError('同一平台账号不能混合不同来源的重叠用量；请保留一种来源，避免重复统计')
            if platform == 'cursor':
                if source != 'cursor_csv':
                    raise ValueError('Cursor 仅支持已核验的 CSV 来源')
                self._cursor_snapshots(db,account,dataset,records)
            if source in ('workbuddy_transcript','trae_cn_enterprise_json','trae_local_sqlite','cursor_csv'):
                for row in records:
                    for alias in row['aliases']:
                        if (db.execute('SELECT 1 FROM aliases WHERE platform=? AND alias=? AND account<>?',
                                       (platform,alias,account)).fetchone() or
                            db.execute('SELECT 1 FROM records WHERE platform=? AND id=? AND account<>?',
                                       (platform,alias,account)).fetchone() or
                            db.execute('SELECT 1 FROM quarantined WHERE platform=? AND id=? AND account<>?',
                                       (platform,alias,account)).fetchone()):
                            raise ValueError('相同来源记录已在另一账号别名下导入或隔离；不能通过新别名重复计入')
            for tid in rejected_tasks:
                db.execute('INSERT OR IGNORE INTO quarantined_tasks VALUES (?,?,?)',(platform,account,tid))
            task_tombstones = {r[0] for r in db.execute('SELECT id FROM quarantined_tasks WHERE platform=? AND account=?', (platform,account))}
            for raw, in db.execute('SELECT data FROM records WHERE platform=? AND account=?', (platform,account)).fetchall():
                old=json.loads(raw)
                if old['task_id'] in task_tombstones:
                    quarantine(old.get('aliases',[old['id']]))
            if source == 'trae_cn_enterprise_json':
                incoming = {}
                for row in records:
                    incoming.setdefault(row['task_id'], set()).add(row['id'])
                existing_groups = {}
                for raw, in db.execute('SELECT data FROM records WHERE platform=? AND account=?', (platform, account)):
                    old = json.loads(raw)
                    existing_groups.setdefault(old['task_id'], set()).add(old['id'])
                for tid, ids in incoming.items():
                    if tid in existing_groups and existing_groups[tid] != ids:
                        raise ValueError('TRAE 同一会话的聚合快照发生变化，不能将不同快照叠加；整批导入已取消')
            quarantine(rejected)
            for row in records:
                ids = set(row['aliases'])
                if row['task_id'] in task_tombstones:
                    quarantine(ids)
                    quarantined += 1
                    continue
                existing_ids = set()
                for alias in ids:
                    old_alias = db.execute('SELECT record_id FROM aliases WHERE platform=? AND account=? AND alias=?',
                                          (platform,account,alias)).fetchone()
                    if old_alias:
                        existing_ids.add(old_alias[0])
                    if db.execute('SELECT 1 FROM records WHERE platform=? AND account=? AND id=?',
                                  (platform,account,alias)).fetchone():
                        existing_ids.add(alias)
                if len(existing_ids) > 1:
                    quarantine(ids | existing_ids)
                    quarantined += 1
                    continue
                if any(db.execute('SELECT 1 FROM quarantined WHERE platform=? AND account=? AND id=?',
                                  (platform,account,alias)).fetchone() for alias in ids | existing_ids):
                    quarantine(ids | existing_ids)
                    quarantined += 1
                    continue
                canonical = next(iter(existing_ids)) if existing_ids else row['id']
                key = (platform,account,canonical)
                existing = db.execute('SELECT data FROM records WHERE platform=? AND account=? AND id=?', key).fetchone()
                if existing:
                    old = json.loads(existing[0])
                    conflict = (old['task_id'] != row['task_id'] or old['total_tokens'] != row['total_tokens'] or
                                old.get('granularity','request') != row['granularity'] or any(
                                    field in old and field in row and old[field] != row[field]
                                    for field in ('input_tokens','output_tokens')))
                    if conflict and source == 'workbuddy_transcript':
                        quarantine(ids | existing_ids)
                        quarantined += 1
                        continue
                    if conflict:
                        raise ValueError('同一请求存在冲突的归属或用量；整批导入已取消，请核对源记录')
                    if source == 'workbuddy_transcript' and (old['at'] != row['at'] or
                            old.get('date_quality')=='ambiguous' or row['date_quality']=='ambiguous'):
                        old['at'],old['date_quality']=None,'ambiguous'
                    elif old['at'] and row['at'] and old['at'] != row['at']:
                        raise ValueError('同一请求存在冲突的用量或时间；整批导入已取消，请核对源记录')
                    elif old['at'] is None and row['at'] is not None:
                        old['at'] = row['at']
                    old['aliases']=sorted(set(old.get('aliases',[old['id']])) | ids)
                    db.execute('UPDATE records SET data=? WHERE platform=? AND account=? AND id=?',
                               (json.dumps(old, ensure_ascii=False), *key))
                else:
                    db.execute('INSERT INTO records VALUES (?,?,?,?)', (*key, json.dumps(row, ensure_ascii=False)))
                    inserted += 1
                for alias in ids:
                    db.execute('INSERT OR IGNORE INTO aliases VALUES (?,?,?,?)', (platform,account,alias,canonical))
            for tid, title, meta in tasks:
                old_meta = db.execute('SELECT metadata FROM tasks WHERE platform=? AND account=? AND id=?', (platform,account,tid)).fetchone()
                if old_meta and json.loads(old_meta[0]).get('is_agent'):
                    meta=json.dumps(dict(is_agent=True))
                db.execute('INSERT INTO tasks VALUES (?,?,?,?,?) ON CONFLICT(platform,account,id) '
                           'DO UPDATE SET title=excluded.title,metadata=excluded.metadata', (platform, account, tid, title, meta))
            total_quarantined = db.execute('SELECT COUNT(*) FROM quarantined WHERE platform=? AND account=?',
                                          (platform, account)).fetchone()[0]
            if total_quarantined:
                warnings.append(f'{total_quarantined} 条存在冲突的请求已隔离，不计入记录用量。')
            if task_tombstones:
                warnings.append(f'{len(task_tombstones)} 个会话的聚合快照存在冲突，整会话用量已隔离。')
            db.execute('INSERT OR REPLACE INTO sources VALUES (?,?,?,?,?)',
                       (platform, account, source, json.dumps(warnings, ensure_ascii=False),
                        datetime.now(timezone.utc).isoformat()))
        return dict(platform=platform, account=account, new_records=inserted,
                    duplicate_records=len(records)-inserted-quarantined,
                    quarantined_records=quarantined, warnings=warnings,
                    scope='recorded_only', account_lifetime_tokens=None)

    def _cursor_snapshots(self, db, account, dataset, records):
        from .cursor import overlaps
        snapshots=dataset.get('snapshots',[])
        known={identity(s.get('id'),'snapshot id') for s in snapshots}
        if not snapshots or any(r.get('snapshot_id') not in known or r.get('task_known') is not False for r in records):
            raise ValueError('Cursor 记录缺少可核验的导出快照或任务范围')
        for s in snapshots:
            sid=s['id'];principal=identity(s.get('principal'),'snapshot principal')
            rows=[r for r in records if r['snapshot_id']==sid]
            if not rows: raise ValueError('Cursor 空快照不可入账')
            dates=[r['at'] for r in rows if r['at'] is not None]
            current=dict(start=min(dates,default=None),end=max(dates,default=None),undated=len(dates)!=len(rows))
            repeated=False
            for other,oid,start,end,undated,owner in db.execute('SELECT * FROM cursor_snapshots').fetchall():
                if other!=account:
                    if oid==sid or owner==principal or 'unknown' in (owner,principal):
                        raise ValueError('Cursor 相同账号或未知身份快照已在另一别名下导入；请沿用原别名')
                    continue
                if owner!=principal and 'unknown' not in (owner,principal):
                    raise ValueError('Cursor 同一账号别名已绑定另一用户；请为确实独立的账号使用独立别名')
                if oid==sid:
                    repeated=True;continue
                if overlaps(current,dict(start=start,end=end,undated=bool(undated))):
                    raise ValueError('Cursor 不同快照的日期范围重叠或未知；没有请求 ID 不能安全相加，请提供一致导出或不重叠范围')
            if not repeated:
                db.execute('INSERT INTO cursor_snapshots VALUES (?,?,?,?,?,?)',
                           (account,sid,current['start'],current['end'],int(current['undated']),principal))

    def datasets(self, platforms=None):
        result = []
        with closing(self.connect()) as db:
            for platform, account, source, warnings, imported in db.execute('SELECT * FROM sources ORDER BY platform,account'):
                if platforms is not None and platform not in platforms:
                    continue
                records = [json.loads(r[0]) for r in db.execute(
                    'SELECT data FROM records WHERE platform=? AND account=? ORDER BY id', (platform, account))]
                tasks = [dict(id=r[0], title=r[1], **json.loads(r[2])) for r in db.execute(
                    'SELECT id,title,metadata FROM tasks WHERE platform=? AND account=? ORDER BY id', (platform, account))]
                result.append(dict(platform=platform, account=account, source=source, records=records,
                                   tasks=tasks, warnings=json.loads(warnings), imported_at=imported))
        return result

    def remember_candidates(self, year, keys):
        with closing(self.connect()) as db, db:
            db.execute('DELETE FROM candidates WHERE year=?', (year,))
            db.executemany('INSERT OR IGNORE INTO candidates VALUES (?,?)', [(year, key) for key in keys])

    def selection(self, year):
        with closing(self.connect()) as db:
            row = db.execute('SELECT key,public_title FROM selections WHERE year=?', (year,)).fetchone()
        return dict(key=row[0], public_title=row[1]) if row else None

    def select(self, year, key, public_title=None):
        key = identity(key, 'task_key')
        if public_title is not None:
            public_title = ' '.join(identity(public_title, 'public_title').split())[:120]
        with closing(self.connect()) as db, db:
            if not db.execute('SELECT 1 FROM candidates WHERE year=? AND key=?', (year, key)).fetchone():
                raise ValueError('该任务不在最近生成的年度候选中，请先生成年度报告并使用其中的 task key')
            db.execute('INSERT OR REPLACE INTO selections VALUES (?,?,?)', (year, key, public_title))
        return dict(year=year, key=key, public_title=public_title, status='selected')


def import_usage(store, platform, path, account='default'):
    if platform == 'workbuddy':
        from .workbuddy import read_workbuddy
        dataset = read_workbuddy(path)
    elif platform == 'trae':
        from .trae import read_trae
        dataset = read_trae(path)
    elif platform == 'cursor':
        from .cursor import read_cursor
        dataset = read_cursor(path)
    else:
        raise ValueError('platform 必须为 workbuddy / trae / cursor')
    if not dataset.get('records') and not any(dataset.get('diagnostics', {}).get(k) for k in ('rejected_record_ids','rejected_task_ids')):
        return dict(platform=platform, new_records=0, scope='recorded_only',
                    warnings=dataset.get('warnings', []) or ['未发现可导入的 Token 记录'])
    return PlatformLedger(store.data).ingest(dataset, account)
