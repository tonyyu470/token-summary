#!/usr/bin/env python3
"""Portable executable for the plugin's MCP server and CLI."""
import sys
import os
from pathlib import Path

# Reuse only this plugin's isolated runtime; never install into system Python.
home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser().resolve()
data = Path(os.environ.get('TOKEN_SUMMARY_DATA_DIR') or home / 'token-summary').expanduser().resolve()
runtime = data / 'runtime-v1'
python = runtime / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
if python.is_file() and Path(sys.prefix).resolve() != runtime.resolve():
    os.execv(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from token_summary.server import main

if __name__ == '__main__':
    main()
