import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_usage import PLUGIN


class AnnualProtocolTests(unittest.TestCase):
    def test_cursor_cli_access_and_import_are_supported_without_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix=[sys.executable, str(PLUGIN/'scripts/token_summary.py'),
                '--codex-home',tmp+'/empty','--data-dir',tmp+'/data']
            run=subprocess.run(prefix+['access-status','--platforms','cursor'],capture_output=True,text=True,timeout=15)
            self.assertEqual(run.returncode,0,run.stderr)
            self.assertEqual(json.loads(run.stdout)['platforms'][0]['platform'],'cursor')
            self.assertFalse(Path(tmp+'/data').exists(),'read-only access preflight must not create a ledger')
            csv=Path(tmp)/'usage.csv'
            csv.write_text('Date,Model,Input (w/o Cache Write),Cache Read,Output Tokens,Total Tokens\n2026-12-01T01:00:00Z,model,10,20,30,60\n')
            run=subprocess.run(prefix+['import','--platform','cursor','--path',str(csv)],capture_output=True,text=True,timeout=15)
            self.assertEqual(run.returncode,0,run.stderr)
            run=subprocess.run(prefix+['year-summary','--platforms','cursor','--year','2026','--no-refresh'],capture_output=True,text=True,timeout=15)
            self.assertEqual(run.returncode,0,run.stderr)
            report=json.loads(run.stdout)
            self.assertEqual(report['platforms'][0]['annual_recorded_tokens'],60)
            self.assertIsNone(report['lifetime_tokens'])
            self.assertEqual(report['candidates'],[])

    def test_cli_reports_missing_platform_as_unknown_without_codex_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = subprocess.run([sys.executable, str(PLUGIN/'scripts/token_summary.py'),
                '--codex-home',tmp+'/empty','--data-dir',tmp+'/data',
                'year-summary','--year','2026','--platforms','trae','--no-refresh'],
                capture_output=True,text=True,timeout=15)
            self.assertEqual(run.returncode,0,run.stderr)
            result=json.loads(run.stdout)
            self.assertIsNone(result['lifetime_tokens'])
            self.assertEqual(result['platforms'][0]['status'],'unavailable')

    def test_real_mcp_year_tools_are_discoverable_and_validate_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            requests=[dict(jsonrpc='2.0',id=1,method='initialize',params={}),
                dict(jsonrpc='2.0',id=2,method='tools/list'),
                dict(jsonrpc='2.0',id=3,method='tools/call',params=dict(name='summarize_year',
                    arguments=dict(year=2026,platforms='workbuddy',refresh=False))),
                dict(jsonrpc='2.0',id=4,method='tools/call',params=dict(name='import_platform_usage',arguments={})),
                dict(jsonrpc='2.0',id=5,method='tools/call',params=dict(name='select_representative_work',
                    arguments=dict(year=2026,task_key='missing'))),
                dict(jsonrpc='2.0',id=6,method='tools/call',params=dict(name='create_year_share',
                    arguments=dict(year=2026,platforms='cursor',refresh=False,theme='echo')))]
            run=subprocess.run([sys.executable,str(PLUGIN/'scripts/token_summary.py'),
                '--codex-home',tmp+'/empty','--data-dir',tmp+'/data','serve'],
                input=''.join(json.dumps(r)+'\n' for r in requests),capture_output=True,text=True,timeout=15)
            self.assertEqual(run.returncode,0,run.stderr)
            replies={r['id']:r for r in map(json.loads,run.stdout.splitlines())}
            names={r['name'] for r in replies[2]['result']['tools']}
            self.assertTrue({'summarize_year','create_year_share','import_platform_usage','select_representative_work','access_status'}<=names)
            self.assertIsNone(replies[3]['result']['structuredContent']['annual_tokens'])
            self.assertTrue(replies[4]['result']['isError'])
            self.assertTrue(replies[5]['result']['isError'])
            self.assertFalse(replies[6]['result']['isError'])
            share=replies[6]['result']['structuredContent']
            self.assertEqual(share['theme'],'echo')
            self.assertEqual([s['theme'] for s in share['styles']],['rhythm','collection','echo'])
            self.assertTrue(Path(share['path']).is_file())
