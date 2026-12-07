"""Offline TRAE imports: documented enterprise JSON or a plaintext DB snapshot.

No authentication files, model calls, usage APIs, decryption or message bodies
are accessed. See docs/trae-source.md for the deliberately bounded coverage.
"""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3


_TOKEN_FIELDS = (
    'prompt_tokens', 'completion_tokens', 'total_tokens', 'prompt_tokens_total',
    'completion_tokens_total', 'input_tokens', 'output_tokens',
    'cache_read_input_tokens', 'cache_creation_input_tokens',
    'reasoning_tokens', 'reasoning_output_tokens',
)
_DB_SUFFIXES = {'.db', '.sqlite', '.sqlite3'}
_MAX_JSON_BYTES = 64 * 1024 * 1024


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode()).hexdigest()


def _integer(value):
    return type(value) is int and 0 <= value <= 2 ** 63 - 1


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _epoch(value, *, milliseconds=False, local=False):
    if not _integer(value) or value == 0:
        return None
    if milliseconds or (local and value >= 100_000_000_000):
        value = value / 1000
    try:
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _inclusive_usage(usage, *, whole_turn=False):
    if not isinstance(usage, dict):
        return None
    for key in _TOKEN_FIELDS:
        if usage.get(key) is not None and not _integer(usage[key]):
            return None
    for a, b in [('prompt_tokens', 'input_tokens'), ('completion_tokens', 'output_tokens'),
                 ('reasoning_tokens', 'reasoning_output_tokens')]:
        if usage.get(a) is not None and usage.get(b) is not None and usage[a] != usage[b]:
            return None
    prompt = usage.get('prompt_tokens', usage.get('input_tokens'))
    completion = usage.get('completion_tokens', usage.get('output_tokens'))
    if whole_turn:
        if prompt is None:
            prompt = usage.get('prompt_tokens_total')
        if completion is None:
            completion = usage.get('completion_tokens_total')
    if not _integer(prompt) or not _integer(completion):
        return None
    total = usage.get('total_tokens')
    # Accept only the evidenced inclusive identity, never infer an unexplained
    # difference as reasoning/cache. The official enterprise format has total.
    if total != prompt + completion or not _integer(total):
        return None
    cached = usage.get('cache_read_input_tokens') or 0
    written = usage.get('cache_creation_input_tokens') or 0
    reasoning = usage.get('reasoning_tokens') or usage.get('reasoning_output_tokens') or 0
    if cached + written > prompt or reasoning > completion:
        return None
    if whole_turn:
        aggregate_prompt = usage.get('prompt_tokens_total') or prompt
        aggregate_completion = usage.get('completion_tokens_total') or completion
        if aggregate_prompt < prompt or aggregate_completion < completion:
            return None
        prompt, completion = aggregate_prompt, aggregate_completion
    if not _integer(prompt + completion):
        return None
    return dict(input_tokens=prompt, output_tokens=completion, total_tokens=prompt + completion)


def _warning(result, message):
    if message not in result['warnings']:
        result['warnings'].append(message)


def _reject(result, count=1, ids=()):
    result['diagnostics']['rejected_records'] += count
    result['diagnostics']['rejected_record_ids'].extend(ids)
    result['coverage']['snapshot_complete'] = False


def _record(key, session_key, at, usage, model, granularity):
    return dict(id='trae:' + _digest(key), task_id='trae:' + _digest(session_key),
                at=at, granularity=granularity, model=_text(model) or 'trae-unknown', **usage)


def _enterprise_snapshot(path, result):
    if path.stat().st_size > _MAX_JSON_BYTES:
        raise ValueError('oversized export')
    raw = json.loads(path.read_text(encoding='utf-8-sig'))
    if (not isinstance(raw, dict) or type(raw.get('code')) is not int or raw['code'] != 0
            or not isinstance(raw.get('data'), dict) or not isinstance(raw['data'].get('items'), list)):
        raise ValueError('unsupported enterprise response')
    rows = raw['data']['items']
    pagination = raw['data'].get('pagination')
    if pagination is not None:
        valid = (isinstance(pagination, dict)
                 and all(_integer(pagination.get(key)) for key in ('page', 'page_size', 'total', 'total_pages'))
                 and pagination['page'] == 1 and pagination['page_size'] > 0
                 and pagination['total_pages'] == 1 and pagination['total'] == len(rows))
        if not valid:
            result['coverage']['snapshot_complete'] = False
            _warning(result, 'TRAE 导出分页不完整或无法核验；仅统计已提供记录，不代表完整时间范围。')
    # Even a fully supplied page does not prove a whole account/history export.
    groups, keys, invalid_groups = defaultdict(list), defaultdict(set), set()
    for row in rows:
        if not isinstance(row, dict):
            _reject(result)
            continue
        user, session = _text(row.get('user_id')), _text(row.get('session_id'))
        group = (user, session)
        if not user or not session:
            _reject(result)
            continue
        departments = row.get('departments', [])
        if (not isinstance(departments, list) or any(
                not isinstance(dept, dict) or not _text(dept.get('department_id')) for dept in departments)):
            _reject(result)
            invalid_groups.add(group)
            continue
        at = _epoch(row.get('start_time'))
        dimensions = [at, *[_text(row.get(key)) for key in
                           ('client', 'model_name', 'model_type', 'model_source',
                            'consumption_source', 'scene')],
                      sorted({_text(dept['department_id']) for dept in departments})]
        key = ['enterprise', *group, dimensions]
        fingerprint = _digest(key)
        usage = _inclusive_usage(row.get('usage'))
        if usage is None:
            _reject(result, ids=['trae:' + fingerprint])
            invalid_groups.add(group)
            continue
        if fingerprint in keys[group]:
            invalid_groups.add(group)
            _reject(result, ids=['trae:' + fingerprint])
            continue
        keys[group].add(fingerprint)
        groups[group].append(_record(key, ['enterprise', *group], at, usage,
                                     row.get('model_name'), 'session_snapshot'))
    if invalid_groups:
        _warning(result, 'TRAE 同一会话包含无效计数或重复聚合键，已排除该会话，未猜测重复行含义。')
        for group in invalid_groups:
            removed = groups.pop(group, [])
            _reject(result, len(removed), [row['id'] for row in removed])
    return groups, invalid_groups


def _read_enterprise(files, result):
    seen, conflicts = {}, set()
    for path in files:
        try:
            groups, invalid = _enterprise_snapshot(path, result)
        except (OSError, UnicodeError, ValueError, RecursionError):
            _warning(result, 'TRAE JSON 文件无法读取或不符合公开企业用量响应格式；未读取凭据或请求接口。')
            result['coverage']['snapshot_complete'] = False
            result['diagnostics']['unreadable_files'] += 1
            continue
        conflicts.update(invalid)
        for group, rows in groups.items():
            rows.sort(key=lambda row: row['id'])
            if group not in seen:
                seen[group] = rows
            elif seen[group] == rows:
                result['diagnostics']['duplicate_records'] += len(rows)
            else:
                conflicts.add(group)
                _reject(result, len(rows), [row['id'] for row in rows])
    if conflicts:
        result['diagnostics']['rejected_task_ids'].extend(
            'trae:' + _digest(['enterprise', *group]) for group in conflicts)
        _warning(result, 'TRAE 跨文件会话快照冲突或聚合粒度不明，已排除冲突会话；请提供一个完整快照，勿叠加日期窗口或分页片段。')
    for group, rows in seen.items():
        if group in conflicts:
            _reject(result, len(rows), [row['id'] for row in rows])
        else:
            result['records'].extend(rows)


def _sqlite_rows(path):
    with path.open('rb') as handle:
        if handle.read(16) != b'SQLite format 3\0':
            raise ValueError('encrypted')
    # immutable snapshots must not silently omit committed changes in a WAL.
    if any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal')):
        raise ValueError('live database')
    before = path.stat()
    uri = path.resolve().as_uri() + '?mode=ro&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        columns = {row['name'] for row in connection.execute('PRAGMA table_info(chat_turn)')}
        if not {'session_id', 'turn_id', 'context', 'created_at'} <= columns:
            raise ValueError('unsupported schema')
        fields = []
        for key in _TOKEN_FIELDS:
            fields.extend([f"json_extract(context, '$.token_usage.{key}') AS {key}",
                           f"json_type(context, '$.token_usage.{key}') AS {key}_type"])
        updated = 'updated_at' if 'updated_at' in columns else 'NULL'
        # A narrow SQL projection keeps prompts, rewritten messages, titles,
        # fee_usage, credentials and scalar history/context-size out of Python.
        query = f"""SELECT session_id, turn_id, created_at, {updated} AS updated_at,
            json_extract(context, '$.chat_start_time') AS chat_start_time,
            json_type(context, '$.chat_start_time') AS chat_start_time_type,
            json_extract(context, '$.persist_user_message_context.model_info.config_name') AS model,
            {', '.join(fields)}
            FROM chat_turn WHERE CASE WHEN json_valid(context)
                THEN json_type(context, '$.token_usage') = 'object' ELSE 0 END"""
        rows = [dict(row) for row in connection.execute(query)]
    after = path.stat()
    if (any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal'))
            or (before.st_mtime_ns, before.st_size, before.st_ino)
            != (after.st_mtime_ns, after.st_size, after.st_ino)):
        raise ValueError('changing snapshot')
    return rows


def _read_sqlite(files, result):
    candidates = defaultdict(list)
    for path in files:
        try:
            rows = _sqlite_rows(path)
        except (OSError, ValueError, sqlite3.Error):
            _warning(result, 'TRAE 数据库加密、仍有 WAL/事务日志或结构不受支持；仅接受无日志的明文 SQLite 快照，不自动获取解密密钥。')
            result['diagnostics']['unreadable_files'] += 1
            result['coverage']['snapshot_complete'] = False
            continue
        for row in rows:
            usage = {key: row[key] for key in _TOKEN_FIELDS if row[key + '_type'] not in (None, 'null')}
            if any(row[key + '_type'] not in (None, 'null', 'integer') for key in _TOKEN_FIELDS):
                usage = None
            counts = _inclusive_usage(usage, whole_turn=True)
            session, turn = _text(row['session_id']), _text(row['turn_id'])
            if not session or not turn or counts is None:
                rejected = ['trae:' + _digest(['local', session, turn])] if session and turn else []
                _reject(result, ids=rejected)
                continue
            at = (_epoch(row['chat_start_time'], milliseconds=True)
                  if row['chat_start_time_type'] == 'integer' else None)
            at = at or _epoch(row['created_at'], local=True)
            revision = _epoch(row['updated_at'], local=True)
            record = _record(['local', session, turn], ['local', session], at, counts, row['model'], 'turn')
            candidates[record['id']].append((revision, record))
    for variants in candidates.values():
        if all(record == variants[0][1] for _, record in variants):
            result['records'].append(variants[0][1])
            result['diagnostics']['duplicate_records'] += len(variants) - 1
            continue
        # Missing/equal revisions cannot establish which snapshot supersedes
        # another. A smaller but newer reported count is a real correction.
        if any(revision is None for revision, _ in variants):
            _reject(result, len(variants), [record['id'] for _, record in variants])
            continue
        latest = max(datetime.fromisoformat(revision) for revision, _ in variants)
        newest = [record for revision, record in variants if datetime.fromisoformat(revision) == latest]
        if any(record != newest[0] for record in newest):
            _reject(result, len(variants), [record['id'] for record in newest])
        else:
            result['records'].append(newest[0])
            result['diagnostics']['duplicate_records'] += len(variants) - 1


def read_trae(path=None):
    """Read an explicit file/directory, or ~/.codex/token-summary/imports/trae.

    JSON is the public CN enterprise response envelope. SQLite is an explicit
    unencrypted, checkpointed chat_turn snapshot; native encrypted stores and
    third-party API caches are not autodiscovered or decrypted.
    """
    result = dict(platform='trae', source='trae_unavailable', records=[], tasks=[], warnings=[],
                  diagnostics=dict(files=0, unreadable_files=0, duplicate_records=0,
                                   rejected_records=0, rejected_record_ids=[], rejected_task_ids=[]),
                  coverage=dict(scope='provided_data', complete_history=False, snapshot_complete=None,
                                dates_complete=True))
    root = Path(path).expanduser() if path is not None else Path.home() / '.codex/token-summary/imports/trae'
    try:
        files = sorted(root.iterdir()) if root.is_dir() else [root] if root.is_file() else []
        # Do not accept the app's credential store even if explicitly selected.
        files = [item for item in files if item.is_file() and item.name.lower() != 'storage.json'
                 and (item.suffix.lower() == '.json' or item.suffix.lower() in _DB_SUFFIXES)]
    except OSError:
        files = []
    result['diagnostics']['files'] = len(files)
    if not files:
        _warning(result, '未找到 TRAE 用量导出；请指定公开企业 JSON 或明文 chat_turn SQLite 快照。未读取账号凭据，缺失数据不等于零用量。')
    else:
        json_files = [item for item in files if item.suffix.lower() == '.json']
        db_files = [item for item in files if item.suffix.lower() in _DB_SUFFIXES]
        if json_files and db_files:
            result['source'] = 'trae_mixed_unsupported'
            result['coverage']['snapshot_complete'] = False
            _warning(result, 'TRAE 会话聚合 JSON 与本地轮次 SQLite 可能覆盖同一用量，请分别导入；已拒绝混合相加。')
        elif json_files:
            result['source'] = 'trae_cn_enterprise_json'
            result['coverage'].update(scope='exported_sessions', granularity='session_aggregate',
                                      timestamp_basis='record_start')
            _warning(result, 'TRAE 企业导出为整会话快照，开始时间不代表全部请求时间；跨日/跨年用量仅计入全范围已记录总量，不参与年度 Token、峰值或活跃天数。')
            _read_enterprise(json_files, result)
        else:
            result['source'] = 'trae_local_sqlite'
            result['coverage'].update(scope='retained_local_history', granularity='turn_aggregate',
                                      timestamp_basis='turn_start')
            _read_sqlite(db_files, result)
    if result['diagnostics']['rejected_records']:
        _warning(result, '部分 TRAE 记录的计数、标识或版本存在歧义，已排除并计入 rejected_records。')
    rejected_ids = set(result['diagnostics']['rejected_record_ids'])
    rejected_tasks = set(result['diagnostics']['rejected_task_ids'])
    result['diagnostics']['rejected_record_ids'] = sorted(rejected_ids)
    result['diagnostics']['rejected_task_ids'] = sorted(rejected_tasks)
    result['records'] = [row for row in result['records']
                         if row['id'] not in rejected_ids and row['task_id'] not in rejected_tasks]
    if files and not result['records']:
        _warning(result, '所提供 TRAE 文件没有可用的 Token 记录；空结果不表示实际用量为零。')
    result['records'].sort(key=lambda row: (row['at'] or '', row['id']))
    for task in sorted({row['task_id'] for row in result['records']}):
        result['tasks'].append(dict(id=task, title='TRAE 会话 ' + task[-8:]))
    dated = [row['at'] for row in result['records'] if row['at'] is not None]
    result['coverage'].update(dates_complete=len(dated) == len(result['records']),
                              observed_start=min(dated, default=None), observed_end=max(dated, default=None))
    if not result['coverage']['dates_complete']:
        _warning(result, '部分 TRAE 用量没有可信时间；保留总量，但不能归入年度、月份或每日统计。')
    _warning(result, 'TRAE 统计仅覆盖所提供导出或保留的本地历史；无法证明全年或账号累计完整，不能换算账单或剩余额度。')
    return result
