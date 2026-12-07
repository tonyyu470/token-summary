"""Read only session metadata, model context, and measured token events."""

import hashlib
import io
import json
import shutil
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import UUID

PARSER_VERSION = 3

FIELDS = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
          'output_tokens', 'reasoning_output_tokens', 'total_tokens')


def timestamp_ms(value):
    if not isinstance(value, str) or not value:
        raise ValueError('Missing event timestamp')
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def token_vector(value):
    if not isinstance(value, dict) or not any(k in value for k in FIELDS):
        raise ValueError('Missing usage counters')
    result = {}
    for k in FIELDS:
        v = value.get(k, 0)
        if type(v) is not int or not 0 <= v < 2**63:
            raise ValueError('Invalid usage counter')
        result[k] = v
    if 'total_tokens' not in value:
        result['total_tokens'] = result['input_tokens'] + result['output_tokens']
    return result


@contextmanager
def open_rollout(path):
    if path.suffix != '.zst':
        with path.open('rb') as stream:
            yield stream
        return
    try:
        from compression import zstd
    except ImportError:
        zstd = None
    if zstd is not None:
        with zstd.open(path, 'rb') as stream:
            yield stream
        return
    try:
        import zstandard
    except ImportError:
        zstandard = None
    if zstandard is not None:
        with path.open('rb') as raw:
            with zstandard.ZstdDecompressor().stream_reader(raw) as reader:
                with io.BufferedReader(reader) as stream:
                    yield stream
        return
    executable = shutil.which('zstd')
    if not executable:
        raise RuntimeError('读取 .zst 日志需要 Python 3.14+、zstandard 模块或 zstd 命令')
    process = subprocess.Popen([executable, '-q', '-d', '-c', '--', str(path)],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        yield process.stdout
        process.stdout.close()
        if process.wait() != 0:
            raise RuntimeError('zstd 解压失败')
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()


class UsageParser:
    def __init__(self, thread_id, created_ms=0, state=None):
        self.thread_id = thread_id
        self.created_ms = created_ms
        self.state = dict(state or {})
        self.state.setdefault('model', 'unknown')
        self.state.setdefault('counter_resets', 0)
        self.state.setdefault('invalid_events', 0)

    def feed(self, event):
        prior = dict(self.state)
        created = self.created_ms
        try:
            return self._feed(event)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            self.state = prior
            self.created_ms = created
            self.state['invalid_events'] += 1
            return []

    def _feed(self, event):
        kind = event.get('type')
        payload = event.get('payload') or {}
        if kind == 'session_meta':
            if payload.get('id') == self.thread_id:
                if payload.get('timestamp'):
                    self.created_ms = timestamp_ms(payload['timestamp'])
                self.state['created_ms'] = self.created_ms
                self.state['forked'] = bool(payload.get('forked_from_id'))
                self.state['cwd'] = str(payload.get('cwd') or '')
            return []
        if kind == 'turn_context':
            if isinstance(payload.get('model'), str) and payload['model']:
                self.state['model'] = payload['model']
            try:
                turn = UUID(payload.get('turn_id', ''))
                turn_ms = (turn.int >> 80) if turn.version == 7 else None
            except (ValueError, TypeError, AttributeError):
                turn_ms = None
            self.state['turn_ms'] = turn_ms
            self.state['turn_id'] = payload.get('turn_id') or ''
            self.state['inherited_turn'] = bool(self.state.get('forked') and turn_ms is not None
                                                and turn_ms < self.state.get('created_ms', self.created_ms))
            return []
        created = self.state.get('created_ms', self.created_ms)
        if kind == 'token_usage_record':
            if payload.get('thread_id', self.thread_id) != self.thread_id:
                return []
            at = timestamp_ms(event.get('timestamp'))
            if created and at < created:
                return []
            vector = token_vector(payload.get('usage'))
            self.state['record_mode'] = True
            response_id = payload.get('response_id')
            identity = str(response_id) if response_id else hashlib.sha256(
                json.dumps([self.thread_id, at, vector, payload.get('turn_id')],
                           sort_keys=True).encode()).hexdigest()
            return [dict(id='response:' + identity, thread_id=self.thread_id,
                         at_ms=at, model=payload.get('model') or self.state['model'],
                         kind='response', date_known=int(at >= (self.state.get('turn_ms') or 0)), **vector)]
        if kind != 'event_msg' or payload.get('type') != 'token_count':
            return []
        info = payload.get('info')
        if not info:
            return []  # Rate-limit notifications carry no new usage.
        if self.state.get('record_mode'):
            return []  # Per-response records and cumulative notifications overlap.
        current = token_vector(info.get('total_token_usage'))
        previous = self.state.get('previous')
        self.state['previous'] = current
        at = timestamp_ms(event.get('timestamp'))
        if (created and at < created) or self.state.get('inherited_turn'):
            self.state['inherited_baseline'] = current['total_tokens']
            return []  # Retain inherited baseline without charging it to this thread.
        if previous == current:
            return []
        if previous and any(current[k] < previous[k] for k in FIELDS):
            self.state['counter_resets'] += 1
            delta = token_vector(info.get('last_token_usage'))
        elif previous:
            delta = {k: current[k] - previous[k] for k in FIELDS}
        elif info.get('last_token_usage'):
            # A first snapshot may include missing/forked history. Only its last
            # request has a trustworthy timestamp; the ledger exposes any gap.
            delta = token_vector(info['last_token_usage'])
        else:
            delta = current
        if delta['total_tokens'] == 0:
            return []
        identity = hashlib.sha256(json.dumps(
            [self.thread_id, self.state.get('turn_id', ''), self.state['counter_resets'], current],
            sort_keys=True).encode()).hexdigest()
        return [dict(id='legacy:' + identity, thread_id=self.thread_id, at_ms=at,
                     model=self.state['model'], kind='legacy',
                     date_known=int(at >= (self.state.get('turn_ms') or 0)), **delta)]
