import json
import os
import subprocess
import sys
import tempfile
import unittest
import venv
from unittest.mock import patch
from pathlib import Path

import test_usage as fixtures
from test_usage import PLUGIN, record, usage
from token_summary.report import export_report


class ExportTests(unittest.TestCase):
    setUp = fixtures.StoreTests.setUp
    tearDown = fixtures.StoreTests.tearDown
    thread = fixtures.StoreTests.thread

    def test_export_escapes_html_and_csv_titles(self):
        self.thread('a', [record('a', 'r1', '2026-11-05T00:00:00Z', usage(100, 10))],
                    title='<script>alert(1)</script>')
        result = export_report(self.store, format='html', period='all')
        content = Path(result['path']).read_text()
        self.assertNotIn('<script>alert(1)</script>', content)
        self.assertIn('&lt;script&gt;', content)
        self.assertIn('110', content)
        import sqlite3
        c = sqlite3.connect(self.home / 'state_5.sqlite')
        c.execute("UPDATE threads SET title='=HYPERLINK(1)'")
        c.commit()
        c.close()
        result = export_report(self.store, format='csv', period='all')
        self.assertIn("'=HYPERLINK(1)", Path(result['path']).read_text())

    def test_export_does_not_allow_arbitrary_extensions_or_overwrite(self):
        with self.assertRaises(ValueError):
            export_report(self.store, format='../../secret')
        a = export_report(self.store, format='json', period='all')
        b = export_report(self.store, format='json', period='all')
        self.assertNotEqual(a['path'], b['path'])
        self.assertTrue(Path(a['path']).is_relative_to((self.data / 'reports').resolve()))


class ProtocolTests(unittest.TestCase):
    def test_store_expands_tilde_consistently_with_runtime_setup(self):
        from token_summary.store import UsageStore
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            store = UsageStore('~/codex-source', '~/usage-ledger')
            self.assertEqual(store.home, (Path(tmp) / 'codex-source').resolve())
            self.assertEqual(store.data, (Path(tmp) / 'usage-ledger').resolve())

    def test_launcher_resolves_relative_runtime_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / 'data/runtime-v1'
            venv.EnvBuilder(with_pip=False).create(runtime)
            env = dict(os.environ, TOKEN_SUMMARY_DATA_DIR='data', CODEX_HOME=str(root / 'empty'))
            run = subprocess.run([sys.executable, str(PLUGIN / 'scripts/token_summary.py'), 'status'],
                                 cwd=root, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(run.stdout)['events'], 0)

    def test_real_stdio_initialize_list_call_and_bad_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            requests = [
                dict(jsonrpc='2.0', id=1, method='initialize', params=dict(protocolVersion='2025-06-18',
                     capabilities={}, clientInfo=dict(name='test', version='1'))),
                dict(jsonrpc='2.0', method='notifications/initialized'),
                dict(jsonrpc='2.0', id=2, method='tools/list'),
                dict(jsonrpc='2.0', id=3, method='tools/call', params=dict(name='usage_status', arguments={})),
                dict(jsonrpc='2.0', id=4, method='tools/call', params=dict(name='summarize_usage', arguments={'period':'bad'})),
                dict(jsonrpc='2.0', id=5, method='tools/call', params=dict(name='summarize_usage', arguments={'data_dir':'/tmp/bad'})),
            ]
            run = subprocess.run([sys.executable, str(PLUGIN / 'scripts/token_summary.py'),
                                  '--codex-home', tmp + '/empty', '--data-dir', tmp + '/data', 'serve'],
                                 input=''.join(json.dumps(r) + '\n' for r in requests), text=True,
                                 capture_output=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stderr)
            replies = [json.loads(line) for line in run.stdout.splitlines()]
            by_id = {r['id']: r for r in replies}
            self.assertEqual(len(replies), 5)
            self.assertEqual(by_id[1]['result']['protocolVersion'], '2025-06-18')
            names = {t['name'] for t in by_id[2]['result']['tools']}
            self.assertTrue({'usage_status','sync_usage','summarize_usage','list_tasks',
                             'export_report','create_share_image'} <= names)
            self.assertEqual(by_id[3]['result']['structuredContent']['events'], 0)
            self.assertTrue(by_id[4]['result']['isError'])
            self.assertTrue(by_id[5]['result']['isError'])


if __name__ == '__main__':
    unittest.main()
