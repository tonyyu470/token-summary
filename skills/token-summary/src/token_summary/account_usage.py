"""Read account statistics through the documented Codex app-server protocol.

Codex owns authentication and the request to its service. This module never
reads credentials, starts a model turn, or uploads the local usage ledger.
"""
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import selectors
import shutil
import subprocess
import time


class AccountUsageError(Exception):
    pass


def unavailable(message, fetched_at=None):
    return dict(status='unavailable', source='codex_app_server', method='account/usage/read',
                fetched_at=fetched_at or datetime.now(timezone.utc).isoformat(),
                lifetime_tokens=None, peak_daily_tokens=None, daily=None,
                daily_through=None, warnings=[], error=message)


def normalize_usage(raw, fetched_at=None):
    if not isinstance(raw, dict) or not isinstance(raw.get('summary'), dict):
        raise AccountUsageError('Codex 账号用量响应格式不受支持。')
    result = unavailable('', fetched_at)
    result.update(status='ok', error=None)
    for source, target in [('lifetimeTokens', 'lifetime_tokens'),
                           ('peakDailyTokens', 'peak_daily_tokens')]:
        value = raw['summary'].get(source)
        if value is not None and (type(value) is not int or value < 0):
            raise AccountUsageError('Codex 账号用量返回了无效的 token 计数。')
        result[target] = value
    if result['lifetime_tokens'] is None:
        result['warnings'].append('Codex 服务端尚未返回累计使用 token 数。')
    buckets = raw.get('dailyUsageBuckets')
    if buckets is not None:
        try:
            if not isinstance(buckets, list):
                raise ValueError()
            days = {}
            for row in buckets:
                day, count = row['startDate'], row['tokens']
                if date.fromisoformat(day).isoformat() != day or type(count) is not int or count < 0:
                    raise ValueError()
                if day in days and days[day] != count:
                    raise ValueError()
                days[day] = count  # Identical duplicate buckets are not charged twice.
            result['daily'] = [dict(date=day, total_tokens=days[day]) for day in sorted(days)]
            result['daily_through'] = max(days, default=None)
        except (ValueError, TypeError, KeyError):
            result['warnings'].append('账号日记录无效或存在冲突，未用本机记录替代。')
    return result


class _Connection:
    def __init__(self, process, selector, deadline):
        self.process, self.selector, self.deadline = process, selector, deadline
        self.buffer = b''

    def send(self, message):
        self.process.stdin.write((json.dumps(message) + '\n').encode())
        self.process.stdin.flush()

    def request(self, request_id, method, params):
        self.send(dict(id=request_id, method=method, params=params))
        while True:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            if b'\n' not in self.buffer:
                if not self.selector.select(remaining):
                    raise TimeoutError()
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise AccountUsageError('Codex 账号用量进程提前退出。')
                self.buffer += chunk
                if len(self.buffer) > 8 * 1024 * 1024:
                    raise AccountUsageError('Codex 账号用量响应超出大小限制。')
                continue
            line, self.buffer = self.buffer.split(b'\n', 1)
            if not line.strip():
                continue
            message = json.loads(line)
            if not isinstance(message, dict) or message.get('id') != request_id:
                continue
            if 'error' in message:
                code = message['error'].get('code') if isinstance(message['error'], dict) else None
                detail = f'（代码 {code}）' if type(code) is int else ''
                raise AccountUsageError(f'Codex 账号用量读取失败{detail}，请检查 Codex 登录、网络与版本。')
            return message.get('result')


def read_account_usage(codex_home, timeout=25):
    executable = shutil.which('codex')
    if not executable:
        return unavailable('未找到 Codex CLI；无法读取账号累计用量，请安装支持 account/usage/read 的 Codex CLI。')
    process = None
    try:
        subprocess_env = dict(os.environ)
        subprocess_env['CODEX_HOME'] = str(Path(codex_home).expanduser().resolve())
        process = subprocess.Popen([executable, 'app-server', '--stdio'],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, env=subprocess_env, bufsize=0)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            connection = _Connection(process, selector, time.monotonic() + timeout)
            connection.request(1, 'initialize', dict(
                clientInfo=dict(name='token-summary', title='token summary', version='1.5.0'),
                capabilities=dict(experimentalApi=True)))
            connection.send(dict(method='initialized', params={}))
            return normalize_usage(connection.request(2, 'account/usage/read', {}))
    except TimeoutError:
        return unavailable('读取 Codex 账号用量超时；未用本机用量替代。')
    except AccountUsageError as exc:
        return unavailable(str(exc))
    except (OSError, ValueError):
        return unavailable('无法读取 Codex 账号用量，请检查 Codex CLI、登录状态与网络。')
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()
