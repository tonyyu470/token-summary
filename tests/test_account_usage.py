import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import test_usage as fixtures  # Adds the plugin source directory to sys.path.
from token_summary.account_usage import AccountUsageError, normalize_usage, read_account_usage


class AccountUsageTests(unittest.TestCase):
    def test_null_metrics_stay_unknown(self):
        result = normalize_usage({'summary': {'lifetimeTokens': None}, 'dailyUsageBuckets': None})
        self.assertIsNone(result['lifetime_tokens'])
        self.assertIsNone(result['peak_daily_tokens'])
        self.assertIsNone(result['daily'])

    def test_invalid_counters_and_conflicting_dates_are_not_summed(self):
        for value in [True, -1, '100', 10.5]:
            with self.subTest(value=value), self.assertRaises(AccountUsageError):
                normalize_usage({'summary': {'lifetimeTokens': value}})
        same = dict(startDate='2026-11-04', tokens=10)
        result = normalize_usage({'summary': {'lifetimeTokens': 10}, 'dailyUsageBuckets': [same, same]})
        self.assertEqual(result['daily'], [dict(date='2026-11-04', total_tokens=10)])
        result = normalize_usage({'summary': {'lifetimeTokens': 10},
                                  'dailyUsageBuckets': [same, dict(startDate='2026-11-04', tokens=11)]})
        self.assertIsNone(result['daily'])
        self.assertEqual(result['lifetime_tokens'], 10)
        self.assertTrue(result['warnings'])

    def test_missing_cli_is_explicitly_unavailable(self):
        with patch('token_summary.account_usage.shutil.which', return_value=None):
            result = read_account_usage('/unused')
        self.assertEqual(result['status'], 'unavailable')
        self.assertIsNone(result['lifetime_tokens'])

    def fake_cli(self, root):
        path = root / 'codex'
        path.write_text('''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
trace = Path(os.environ['TOKEN_SUMMARY_TEST_TRACE'])
trace.write_text(json.dumps({'pid': os.getpid(), 'home': os.environ['CODEX_HOME']})+'\\n')
assert sys.argv[1:] == ['app-server', '--stdio']
for line in sys.stdin:
    message = json.loads(line)
    with trace.open('a') as f: f.write(json.dumps(message)+'\\n')
    if message['method'] == 'initialize':
        # Coalesced notification and reply exercise the client's byte buffering.
        sys.stdout.write(json.dumps({'method':'notice','params':{}})+'\\n'+json.dumps({'id':message['id'],'result':{}})+'\\n')
        sys.stdout.flush()
    elif message['method'] == 'account/usage/read':
        if os.environ.get('TOKEN_SUMMARY_TEST_HANG') == '1':
            time.sleep(30)
        result = json.loads(os.environ['TOKEN_SUMMARY_TEST_RESPONSE'])
        print(json.dumps(dict(id=message['id'], **result)), flush=True)
''')
        path.chmod(0o700)
        return path

    def test_real_stdio_reads_only_account_statistics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'selected-codex-home'
            trace = root / 'trace'
            payload = dict(result=dict(summary=dict(lifetimeTokens=123456789012, peakDailyTokens=1234567890),
                                       dailyUsageBuckets=[dict(startDate='2026-08-13', tokens=1234567890)]))
            with patch('token_summary.account_usage.shutil.which', return_value=str(self.fake_cli(root))), \
                 patch.dict(os.environ, TOKEN_SUMMARY_TEST_TRACE=str(trace),
                            TOKEN_SUMMARY_TEST_RESPONSE=json.dumps(payload)):
                result = read_account_usage(home, timeout=3)
            self.assertEqual(result['lifetime_tokens'], 123456789012)
            self.assertEqual(result['daily_through'], '2026-08-13')
            log = [json.loads(line) for line in trace.read_text().splitlines()]
            self.assertEqual(log[0]['home'], str(home.resolve()))
            self.assertEqual([m['method'] for m in log[1:]], ['initialize', 'initialized', 'account/usage/read'])
            self.assertEqual(log[-1]['params'], {})
            with self.assertRaises(ProcessLookupError):
                os.kill(log[0]['pid'], 0)

    def test_timeout_and_rpc_error_do_not_expose_raw_server_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace = root / 'trace'
            with patch('token_summary.account_usage.shutil.which', return_value=str(self.fake_cli(root))), \
                 patch.dict(os.environ, TOKEN_SUMMARY_TEST_TRACE=str(trace), TOKEN_SUMMARY_TEST_HANG='1',
                            TOKEN_SUMMARY_TEST_RESPONSE='{}'):
                started = time.monotonic()
                result = read_account_usage(root, timeout=0.3)
            self.assertLess(time.monotonic() - started, 3)
            self.assertEqual(result['status'], 'unavailable')
            self.assertIn('超时', result['error'])
            pid = json.loads(trace.read_text().splitlines()[0])['pid']
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
            with patch('token_summary.account_usage.shutil.which', return_value=str(self.fake_cli(root))), \
                 patch.dict(os.environ, TOKEN_SUMMARY_TEST_TRACE=str(trace), TOKEN_SUMMARY_TEST_HANG='0',
                            TOKEN_SUMMARY_TEST_RESPONSE=json.dumps(dict(error=dict(code=-32601, message='private credential')))):
                result = read_account_usage(root, timeout=3)
            self.assertEqual(result['status'], 'unavailable')
            self.assertIn('-32601', result['error'])
            self.assertNotIn('private credential', json.dumps(result))
