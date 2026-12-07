import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from contextlib import closing, redirect_stderr, redirect_stdout

import test_usage as fixtures  # Adds the plugin source directory to sys.path.
from token_summary.access import access_status


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = SimpleNamespace(home=self.root / 'codex-home', data=self.root / 'data')
        self.user_home = self.root / 'user-home'
        self.home_patch = patch('token_summary.access.Path.home', return_value=self.user_home)
        self.home_patch.start()
        self.addCleanup(self.home_patch.stop)

    def fake_cli(self, stdout='', stderr='', returncode=0, delay=0):
        path = self.root / 'codex'
        trace = self.root / 'trace.json'
        path.write_text('#!' + sys.executable + '\n' +
                        'import json, os, sys, time\n' +
                        'from pathlib import Path\n' +
                        'Path(' + repr(str(trace)) + ').write_text(json.dumps({' +
                        '"args":sys.argv[1:], "home":os.environ.get("CODEX_HOME"), "pid":os.getpid()}))\n' +
                        'time.sleep(' + repr(delay) + ')\n' +
                        'sys.stdout.write(' + repr(stdout) + ')\n' +
                        'sys.stderr.write(' + repr(stderr) + ')\n' +
                        'sys.exit(' + repr(returncode) + ')\n')
        path.chmod(0o700)
        return path, trace

    def codex_result(self, stdout='', stderr='', returncode=0):
        cli, trace = self.fake_cli(stdout, stderr, returncode)
        with patch('token_summary.access.shutil.which', return_value=str(cli)):
            result = access_status(self.store, 'codex')
        self.assertEqual(json.loads(trace.read_text())['args'], ['login', 'status'])
        self.assertEqual(json.loads(trace.read_text())['home'], str(self.store.home.resolve()))
        self.assertTrue(result['read_only'])
        self.assertEqual(len(result['platforms']), 1)
        return result['platforms'][0]

    def test_chatgpt_and_official_access_token_modes_are_ready(self):
        for message in ('Logged in using ChatGPT', 'Logged in using access token',
                        'Logged in using personal access token'):
            for stream in ('stdout', 'stderr'):
                with self.subTest(message=message, stream=stream):
                    result = self.codex_result(**{stream: message + '\n'})
                    self.assertEqual(result['status'], 'ready')

    def test_api_key_modes_are_not_mistaken_for_account_login(self):
        for message in ('Logged in using an API key - sk-secret-key',
                        'API key configured - sk-secret-key\nAPI key authentication notice',
                        'Logged in using Amazon Bedrock API key',
                        'Logged in using Amazon Bedrock AWS access keys'):
            with self.subTest(message=message):
                result = self.codex_result(stderr=message + '\n')
                self.assertEqual(result['status'], 'api_key_unsupported')
                self.assertNotIn('sk-secret-key', json.dumps(result))

    def test_workload_identity_requires_explicit_chatgpt_account_classification(self):
        for detail, expected in (
            ('ChatGPT principal ID: secret-principal\nWorkspace ID: secret-workspace\nAccount email: private@example.test', 'ready'),
            ('API service account ID: secret-service\nAPI project ID: secret-project', 'api_key_unsupported'),
            ('', 'unknown'),
        ):
            with self.subTest(expected=expected):
                result = self.codex_result(stderr='Logged in using workload identity\n' + detail)
                self.assertEqual(result['status'], expected)
                serialized = json.dumps(result)
                for secret in ('secret-principal', 'secret-workspace', 'private@example.test', 'secret-service', 'secret-project'):
                    self.assertNotIn(secret, serialized)

    def test_only_explicit_signed_out_response_requests_login(self):
        self.assertEqual(self.codex_result(stderr='Not logged in\n', returncode=1)['status'], 'login_required')
        for stderr, code in (
            ('Error checking login status: permission denied', 1),
            ('Could not determine whether user is not logged in', 1),
            ('Not logged in\nError reading config', 1),
            ('Not logged in', 2),
            ('Not logged in', 0),
            ('Logged in using ChatGPT', 1),
            ('', 0),
        ):
            with self.subTest(stderr=stderr, code=code):
                self.assertEqual(self.codex_result(stderr=stderr, returncode=code)['status'], 'unknown')

    def test_missing_cli_is_reported_without_starting_any_process(self):
        with patch('token_summary.access.shutil.which', return_value=None), \
             patch('token_summary.access.subprocess.run', side_effect=AssertionError('must not start process')):
            result = access_status(self.store, 'codex')
        self.assertEqual(result['platforms'][0]['status'], 'cli_missing')

    def test_timeout_is_unknown_and_process_is_stopped(self):
        cli, trace = self.fake_cli(delay=30)
        with patch('token_summary.access.shutil.which', return_value=str(cli)), \
             patch('token_summary.access._LOGIN_TIMEOUT_SECONDS', 1):
            started = time.monotonic()
            result = access_status(self.store, 'codex')
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(result['platforms'][0]['status'], 'unknown')
        with self.assertRaises(ProcessLookupError):
            os.kill(json.loads(trace.read_text())['pid'], 0)

    def test_os_error_and_secret_output_never_escape_into_result_or_console(self):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            result = self.codex_result(stdout='account=private@example.test token=sk-raw-secret\n',
                                       stderr='Logged in using ChatGPT\nworkspace=secret-identity\n')
            self.assertEqual(result['status'], 'ready')
            with patch('token_summary.access.shutil.which', return_value='/fake/codex'), \
                 patch('token_summary.access.subprocess.run', side_effect=OSError('sk-exception-secret')):
                failed = access_status(self.store, 'codex')
        self.assertEqual(failed['platforms'][0]['status'], 'unknown')
        serialized = json.dumps([result, failed]) + output.getvalue() + errors.getvalue()
        for secret in ('private@example.test', 'sk-raw-secret', 'secret-identity', 'sk-exception-secret'):
            self.assertNotIn(secret, serialized)
        self.assertEqual(output.getvalue() + errors.getvalue(), '')

    def test_external_only_selection_never_probes_codex(self):
        with patch('token_summary.access.shutil.which', side_effect=AssertionError('must not look up CLI')), \
             patch('token_summary.access.subprocess.run', side_effect=AssertionError('must not start process')):
            result = access_status(self.store, 'workbuddy,trae,cursor')
        self.assertEqual([p['platform'] for p in result['platforms']], ['workbuddy', 'trae', 'cursor'])
        self.assertEqual([p['status'] for p in result['platforms']], ['source_required'] * 3)
        self.assertFalse(self.store.home.exists())
        self.assertFalse(self.store.data.exists())

    def test_source_discovery_uses_store_data_and_file_metadata_without_reading_contents(self):
        files = [self.user_home / '.workbuddy-ai/projects/project/transcript.jsonl',
                 self.store.data / 'imports/trae/export.json',
                 self.store.data / 'imports/cursor/export.csv']
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('content must not be read by access check')
        before = {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in self.root.rglob('*') if p.is_file()}
        with patch.object(Path, 'open', side_effect=AssertionError('access check must not read source content')):
            result = access_status(self.store, 'workbuddy,trae,cursor')
        self.assertEqual([p['status'] for p in result['platforms']], ['ready'] * 3)
        self.assertTrue(all(p['source_available'] for p in result['platforms']))
        self.assertTrue(all(p['source_validation'] == 'not_checked' for p in result['platforms']))
        after = {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_credentials_tool_results_and_symlinks_do_not_count_as_sources(self):
        credential = self.store.data / 'imports/trae/storage.json'
        credential.parent.mkdir(parents=True)
        credential.write_text('private credentials')
        auth = credential.with_name('auth.json')
        auth.write_text('private credentials')
        tool_result = self.user_home / '.workbuddy/projects/p/tool-results/tool.jsonl'
        tool_result.parent.mkdir(parents=True)
        tool_result.write_text('not a transcript')
        csv_dir = self.store.data / 'imports/cursor'
        csv_dir.mkdir(parents=True)
        (csv_dir / 'linked.csv').symlink_to(credential)
        result = access_status(self.store, 'workbuddy,trae,cursor')
        self.assertEqual([p['status'] for p in result['platforms']], ['source_required'] * 3)

    def test_retained_imports_do_not_require_export_or_app_installation_again(self):
        self.store.data.mkdir()
        path = self.store.data / 'platform-usage.sqlite3'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE records (platform TEXT, account TEXT, id TEXT, data TEXT)')
            db.execute('INSERT INTO records VALUES (?, ?, ?, ?)', ('cursor', 'private-account', 'private-id', 'private-data'))
        before = path.read_bytes()
        result = access_status(self.store, 'cursor')['platforms'][0]
        self.assertEqual(result['status'], 'ready')
        self.assertEqual(result['source_validation'], 'previously_imported')
        self.assertEqual(before, path.read_bytes())
        self.assertEqual([p.name for p in self.store.data.iterdir()], ['platform-usage.sqlite3'])
        self.assertNotIn('private-', json.dumps(result))

    def test_ledger_wal_appearing_during_check_is_unknown(self):
        self.store.data.mkdir()
        path = self.store.data / 'platform-usage.sqlite3'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE records (platform TEXT)')
            db.execute('INSERT INTO records VALUES (?)', ('cursor',))
        connect = sqlite3.connect

        def connect_while_import_starts(*args, **kwargs):
            connection = connect(*args, **kwargs)
            Path(str(path) + '-wal').touch()
            return connection

        with patch('token_summary.access.sqlite3.connect', side_effect=connect_while_import_starts):
            result = access_status(self.store, 'cursor')['platforms'][0]
        self.assertEqual(result['status'], 'unknown')
        self.assertIsNone(result['source_available'])

    def test_unreadable_ledger_is_unknown_instead_of_absent(self):
        self.store.data.mkdir()
        (self.store.data / 'platform-usage.sqlite3').write_text('not a database; secret-data')
        result = access_status(self.store, 'cursor')
        self.assertEqual(result['platforms'][0]['status'], 'unknown')
        self.assertIsNone(result['platforms'][0]['source_available'])
        self.assertNotIn('secret-data', json.dumps(result))

    def test_invalid_selection_is_rejected_before_any_probe(self):
        with patch('token_summary.access.shutil.which', side_effect=AssertionError('must not look up CLI')):
            for selection in ('', 'codex,unknown', 'cursor,,trae', None, ['codex']):
                with self.subTest(selection=selection), self.assertRaises(ValueError):
                    access_status(self.store, selection)


if __name__ == '__main__':
    unittest.main()
