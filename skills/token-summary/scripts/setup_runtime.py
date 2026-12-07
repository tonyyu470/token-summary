"""Install optional image/segmentation dependencies in a dedicated local venv."""
import os
from pathlib import Path
import subprocess
import sys
import venv

if sys.version_info < (3, 11):
    raise SystemExit('图片功能需要 Python 3.11 或更新版本。')
root = Path(__file__).resolve().parents[1]
home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').expanduser().resolve()
data = Path(os.environ.get('TOKEN_SUMMARY_DATA_DIR') or home / 'token-summary').expanduser().resolve()
runtime = data / 'runtime-v1'
python = runtime / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
data.mkdir(parents=True, exist_ok=True, mode=0o700)
if not python.exists():
    venv.EnvBuilder(with_pip=True).create(runtime)
subprocess.run([str(python), '-m', 'pip', 'install', '--disable-pip-version-check',
                '-r', str(root / 'requirements.txt')], check=True)
print(str(python))
