"""Conservative, read-only WorkBuddy transcript usage adapter.

The schema is based on pinned public implementations, not a local client capture.
See docs/workbuddy-source.md. Context watermarks, credits and trace aggregates
are deliberately not token sources. This module does not read credentials.
"""

import hashlib
import json
import os
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


_INPUT = ('inputTokens', 'input_tokens', 'prompt_tokens')
_OUTPUT = ('outputTokens', 'output_tokens', 'completion_tokens')
_TOTAL = ('totalTokens', 'total_tokens')
_CACHE = ('cache_read_input_tokens', 'cacheReadInputTokens', 'cacheTokens',
          'prompt_cache_hit_tokens', 'cached_tokens', 'cachedTokens', 'cachedInputTokens',
          'cache_creation_input_tokens', 'cacheCreationInputTokens',
          'cachedWriteTokens', 'prompt_cache_write_tokens')
_REASONING = ('completion_thinking_tokens', 'completionThinkingTokens',
              'reasoningTokens', 'reasoning_tokens', 'reasoning_output_tokens',
              'reasoningOutputTokens')
_OTHER_COUNTERS = ('prompt_cache_miss_tokens', 'cachedMissTokens', 'cacheMissTokens')
_DETAILS = ('inputTokensDetails', 'outputTokensDetails', 'prompt_tokens_details',
            'completion_tokens_details', 'input_tokens_details', 'output_tokens_details')
_COUNTERS = set(_INPUT + _OUTPUT + _TOTAL + _CACHE + _REASONING + _OTHER_COUNTERS)
_FORK_FIELDS = ('forkedFrom', 'forked_from', 'forkedFromId', 'forked_from_id')
_DIAGNOSTIC_KEYS = (
    'files_scanned', 'unreadable_files', 'malformed_lines', 'skipped_symlinks',
    'usage_candidates', 'invalid_usage_records', 'unknown_usage_records',
    'missing_identity_records', 'unsupported_records', 'duplicate_records',
    'conflicting_records', 'unattributed_copy_records', 'undated_records',
    'metadata_errors', 'accepted_records', 'unknown_fork_files',
)


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _counter(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError('Invalid token counter')
    return value


def _one(usage, names):
    values = [_counter(usage[key]) for key in names if key in usage]
    if len(set(values)) > 1:
        raise ValueError('Conflicting token aliases')
    return values[0] if values else None


def _validate_detail(value):
    if isinstance(value, list):
        for item in value:
            _validate_detail(item)
    elif isinstance(value, dict):
        for name, item in value.items():
            if name in _COUNTERS or name.endswith('_tokens'):
                _counter(item)
            elif isinstance(item, (dict, list)):
                _validate_detail(item)
    else:
        raise ValueError('Invalid token details')


def _detail_subset(value, names):
    if isinstance(value, list):
        return sum(_detail_subset(item, names) for item in value)
    return _one(value, names) or 0


def _validate_subsets(usage, inp, out, total):
    """Breakdowns may partition inclusive counts, but cannot exceed them."""
    input_bound = total if inp is None else inp
    output_bound = total if out is None else out
    for bound, names in ((input_bound, _CACHE + _OTHER_COUNTERS), (output_bound, _REASONING)):
        if any(usage.get(name, 0) > bound for name in names):
            raise ValueError('Token subset exceeds inclusive count')
    detail_groups = (
        (input_bound, ('inputTokensDetails', 'prompt_tokens_details', 'input_tokens_details'),
         ('cached_tokens', 'cachedTokens')),
        (output_bound, ('outputTokensDetails', 'completion_tokens_details', 'output_tokens_details'),
         ('reasoning_tokens', 'reasoningTokens')),
    )
    for bound, fields, names in detail_groups:
        for field in fields:
            if field in usage and _detail_subset(usage[field], names) > bound:
                raise ValueError('Token detail subset exceeds inclusive count')


def _usage_object(usage):
    """Return measured inclusive input/output; never add breakdowns again."""
    if not isinstance(usage, dict):
        raise ValueError('Invalid usage object')
    for name, value in usage.items():
        if name in _COUNTERS or name.endswith('_tokens'):
            _counter(value)
        elif name in _DETAILS:
            _validate_detail(value)
    if 'requests' in usage and _counter(usage['requests']) != 1:
        return None  # An aggregate is not a proven individual response.
    inp, out, total = (_one(usage, names) for names in (_INPUT, _OUTPUT, _TOTAL))
    if total is None:
        if inp is None or out is None:
            return None
        # Bare legacy input/output is supported. Scalar cache/reasoning in a
        # snake-case record without a total can use provider-specific semantics.
        if not any(key in usage for key in ('inputTokens', 'prompt_tokens')):
            if any(usage.get(key, 0) > 0 for key in _CACHE + _REASONING):
                return None
        total = _counter(inp + out)
    if inp is not None and out is not None and total != inp + out:
        raise ValueError('Unverified inclusive total')
    if any(value is not None and value > total for value in (inp, out)):
        raise ValueError('Invalid component total')
    _validate_subsets(usage, inp, out, total)
    result = {'total_tokens': total}
    if inp is not None:
        result['input_tokens'] = inp
    if out is not None:
        result['output_tokens'] = out
    return result


def _usage(row):
    provider = row.get('providerData')
    provider = provider if isinstance(provider, dict) else {}
    message = row.get('message')
    message = message if isinstance(message, dict) else {}
    found = []
    for container, key in ((provider, 'usage'), (message, 'usage'), (provider, 'rawUsage')):
        if key in container:
            value = _usage_object(container[key])
            if value is not None:
                found.append(value)
    if not found:
        return None
    merged = {}
    for value in found:
        for key, count in value.items():
            if key in merged and merged[key] != count:
                raise ValueError('Conflicting usage representations')
            merged[key] = count
    return merged


def _timestamp(value):
    try:
        if type(value) is int and 10**11 <= value < 2**63:
            parsed = datetime.fromtimestamp(value / 1000, timezone.utc)
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                return None
        else:
            return None
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _record_aliases(row):
    provider = row.get('providerData')
    provider = provider if isinstance(provider, dict) else {}
    response_id = _text(provider.get('messageId'))
    event_id = _text(row.get('id'))
    aliases = []
    for kind, identifier in (('event', event_id), ('response', response_id)):
        if identifier:
            digest = hashlib.sha256(identifier.encode('utf-8')).hexdigest()
            aliases.append(f'workbuddy:{kind}:{digest}')
    return sorted(aliases)


def _alias_groups(groups, links):
    """Join only identities that co-occur on a usage-bearing native record."""
    neighbors = defaultdict(set)
    for aliases in links:
        for alias in aliases:
            neighbors[alias].update(aliases)
    seen = set()
    for start in sorted(neighbors):
        if start in seen:
            continue
        pending, component = [start], set()
        while pending:
            alias = pending.pop()
            if alias in component:
                continue
            component.add(alias)
            pending.extend(neighbors[alias] - component)
        seen.update(component)
        entries = [entry for alias in sorted(component) for entry in groups.get(alias, ())]
        yield sorted(component), entries


def _title(titles, session, value, priority):
    title = _text(value)
    if title and (session not in titles or priority >= titles[session][0]):
        titles[session] = (priority, title[:240])


def _database_titles(home, titles, diagnostics):
    path = home / 'workbuddy.db'
    if not path.is_file() or path.is_symlink():
        return
    sidecars = [Path(str(path) + suffix) for suffix in ('-wal', '-journal')]
    if any(item.exists() for item in sidecars):
        diagnostics['metadata_errors'] += 1
        return
    try:
        # Only the sessions table is read. session_usage.used/size are context
        # watermarks, and neither credit_json nor account tables are accessed.
        # A normal read-only WAL connection can still create a -shm file.
        # Metadata is optional: use only a checkpointed, immutable snapshot.
        connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)
        metadata = {}
        try:
            fields = {row[1] for row in connection.execute('PRAGMA table_info(sessions)')}
            if 'id' not in fields:
                return
            columns = ['id'] + [key for key in ('title', 'custom_title') if key in fields]
            for row in connection.execute('SELECT ' + ', '.join(columns) + ' FROM sessions'):
                values = dict(zip(columns, row))
                session = _text(values['id'])
                if session:
                    _title(metadata, session, values.get('title'), 2)
                    _title(metadata, session, values.get('custom_title'), 4)
        finally:
            connection.close()
        if any(item.exists() for item in sidecars):
            diagnostics['metadata_errors'] += 1
            return
        for session, (priority, value) in metadata.items():
            _title(titles, session, value, priority)
    except sqlite3.Error:
        diagnostics['metadata_errors'] += 1


def _sources(path):
    roots = [Path(path).expanduser()] if path is not None else [
        Path.home() / '.workbuddy', Path.home() / '.workbuddy-ai',
    ]
    for root in roots:
        if root.is_symlink():
            yield root, None, None
        elif root.is_file() and root.suffix == '.jsonl':
            home = next((p.parent for p in root.parents if p.name == 'projects'), None)
            yield root, home, root
        elif root.is_dir():
            home = root.parent if root.name == 'projects' else root
            yield root, home, root if root.name == 'projects' else root / 'projects'


def _files(source, diagnostics):
    if source is None or source.is_symlink():
        diagnostics['skipped_symlinks'] += 1
        return
    if source.is_file():
        yield source
        return
    for parent, dirs, files in os.walk(source, followlinks=False):
        safe = []
        for name in sorted(dirs):
            if (Path(parent) / name).is_symlink():
                diagnostics['skipped_symlinks'] += 1
            elif name != 'tool-results':
                safe.append(name)
        dirs[:] = safe
        for name in sorted(files):
            target = Path(parent) / name
            if name.endswith('.jsonl'):
                if target.is_symlink():
                    diagnostics['skipped_symlinks'] += 1
                else:
                    yield target


def _read_file(path, groups, titles, diagnostics, rejected, agent_sessions, alias_links):
    diagnostics['files_scanned'] += 1
    file_ids, unknown_fork = set(), False
    try:
        with path.open('rb') as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, UnicodeError):
                    diagnostics['malformed_lines'] += 1
                    continue
                if not isinstance(row, dict):
                    continue
                provider = row.get('providerData')
                provider = provider if isinstance(provider, dict) else {}
                has_fork = any(key in value for value in (row, provider) for key in _FORK_FIELDS)
                unknown_fork = unknown_fork or has_fork
                session = _text(row.get('sessionId')) or path.stem
                if 'subagents' in path.parts:
                    agent_sessions.add(session)
                if row.get('type') in ('ai-title', 'custom-title'):
                    custom = row['type'] == 'custom-title'
                    _title(titles, session, row.get('customTitle' if custom else 'aiTitle'), 3 if custom else 1)
                    continue
                message = row.get('message')
                message = message if isinstance(message, dict) else {}
                carrier = (row.get('type') == 'function_call' or
                           row.get('type') == 'message' and row.get('role', message.get('role')) == 'assistant')
                if not carrier or not any('usage' in value or 'rawUsage' in value
                                          for value in (provider, message)):
                    continue
                diagnostics['usage_candidates'] += 1
                aliases = _record_aliases(row)
                identity = next((key for key in aliases if key.startswith('workbuddy:response:')),
                                aliases[0] if aliases else None)
                file_ids.update(aliases)
                if (row.get('status', message.get('status')) not in (None, 'completed') or
                        has_fork):
                    diagnostics['unsupported_records'] += 1
                    if has_fork:
                        rejected.update(aliases)
                    continue
                alias_links.append(aliases)
                try:
                    tokens = _usage(row)
                except ValueError:
                    diagnostics['invalid_usage_records'] += 1
                    rejected.update(aliases)
                    continue
                if tokens is None:
                    diagnostics['unknown_usage_records'] += 1
                    continue
                if not identity:
                    diagnostics['missing_identity_records'] += 1
                    continue
                model = (_text(provider.get('model')) or _text(provider.get('requestModelId'))
                         or _text(message.get('model')))
                groups[identity].append({
                    'id': identity, 'task_id': session,
                    'at': _timestamp(row.get('timestamp')), 'model': model,
                    'event_id': _text(row.get('id')), **tokens,
                })
    except OSError:
        diagnostics['unreadable_files'] += 1
    if unknown_fork:
        diagnostics['unknown_fork_files'] += 1
        rejected.update(file_ids)


def read_workbuddy(path=None):
    """Read an installation root, its projects directory, or one JSONL file.

    With no path, inspect both known WorkBuddy homes. Returned usage is a
    recoverable local subset. Persist rejected_record_ids as quarantined IDs:
    later disappearance of one conflicting copy must not silently revive it.
    """
    diagnostics = dict.fromkeys(_DIAGNOSTIC_KEYS, 0)
    groups, titles, rejected = defaultdict(list), {}, set()
    agent_sessions = set()
    alias_links = []
    sources = list(_sources(path))
    scanned = set()
    for _, home, source in sources:
        if home is not None:
            _database_titles(home, titles, diagnostics)
        for target in _files(source, diagnostics):
            resolved = target.resolve()
            if resolved not in scanned:
                scanned.add(resolved)
                _read_file(target, groups, titles, diagnostics, rejected, agent_sessions, alias_links)
    records = []
    for aliases, entries in _alias_groups(groups, alias_links):
        response_keys = [key for key in aliases if key.startswith('workbuddy:response:')]
        if len(response_keys) > 1 or rejected.intersection(aliases):
            rejected.update(aliases)
            diagnostics['conflicting_records'] += len(entries)
            continue
        if not entries:
            continue
        identity = response_keys[0] if response_keys else aliases[0]
        vectors = {tuple(entry.get(key) for key in ('total_tokens', 'input_tokens', 'output_tokens'))
                   for entry in entries}
        sessions = {entry['task_id'] for entry in entries}
        if len(sessions) > 1:
            fingerprints = [{(entry['event_id'], entry['at']) for entry in entries
                             if entry['task_id'] == session and entry['event_id'] and entry['at']}
                            for session in sessions]
            if set.intersection(*fingerprints):
                diagnostics['unattributed_copy_records'] += 1
            # Copy evidence identifies repeated consumption, not the original
            # task. Without native lineage, do not choose a task by path order.
            rejected.update(aliases)
        if len(vectors) > 1 or rejected.intersection(aliases):
            rejected.update(aliases)
            diagnostics['conflicting_records'] += len(entries)
            continue
        record = {key: value for key, value in entries[0].items() if key not in ('event_id', 'model')}
        record['id'] = identity
        record['aliases'] = aliases
        dates = {entry['at'] for entry in entries}
        ambiguous_date = len(entries) > 1 and (len(dates) > 1 or None in dates)
        record['at'] = None if ambiguous_date else next(iter(dates))
        record['date_quality'] = ('ambiguous' if ambiguous_date else
                                  'known' if record['at'] is not None else 'unknown')
        models = {entry['model'] for entry in entries if entry['model']}
        if len(models) == 1:
            record['model'] = next(iter(models))
        diagnostics['duplicate_records'] += len(entries) - 1
        diagnostics['undated_records'] += record['at'] is None
        records.append(record)
    diagnostics['accepted_records'] = len(records)
    diagnostics['rejected_record_ids'] = sorted(rejected)
    warnings = ['WorkBuddy 依据公开格式和合成样本适配，尚未在真实客户端验证；仅统计本机可恢复调用，不代表账号或全年完整累计。']
    if not sources:
        warnings.append('未找到 WorkBuddy 本地数据目录或指定的 transcript 文件。')
    elif not scanned:
        warnings.append('未找到 WorkBuddy transcript；积分、上下文水位和 trace 汇总未转为累计 token。')
    elif not records:
        warnings.append('本次未找到可可靠计入的 WorkBuddy 逐调用 token。')
    explanations = {
        'invalid_usage_records': 'token 字段无效或多份 usage 相互矛盾，已隔离',
        'unknown_usage_records': 'usage 的累计或缓存语义未获验证，未计入',
        'missing_identity_records': '缺少可去重的响应或行 ID，未计入',
        'unsupported_records': '响应未完成或含未验证的 fork 元数据，未计入',
        'conflicting_records': '响应 ID 冲突或原任务归属不明，已隔离',
        'undated_records': '调用时间缺失或冲突，保留为无日期用量',
        'malformed_lines': '日志行损坏或尚未写完，未计入',
        'unreadable_files': 'transcript 无法读取，覆盖范围有缺口',
        'metadata_errors': '会话数据库不可读，部分任务标题不可用',
        'skipped_symlinks': '符号链接未跟随',
        'unknown_fork_files': '文件包含未验证的 fork 元数据，其调用已隔离',
    }
    for key, explanation in explanations.items():
        if diagnostics[key]:
            warnings.append(f'WorkBuddy：{diagnostics[key]} 条{explanation}。')
    return {
        'platform': 'workbuddy', 'source': 'workbuddy_transcript', 'records': records,
        'tasks': [{'id': session, 'title': titles.get(session, (0, 'WorkBuddy 会话'))[1],
                   'is_agent': session in agent_sessions}
                  for session in sorted({record['task_id'] for record in records})],
        'warnings': warnings, 'diagnostics': diagnostics,
        'coverage': {'source_available': bool(sources), 'complete_history': False,
                     'basis': 'local_completed_response_usage',
                     'client_validation': 'not_verified_on_real_client'},
    }
