"""Build the installable skill ZIP and its SHA-256 checksum."""
import ast
import hashlib
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skills/token-summary'
module = ast.parse((SKILL / 'src/token_summary/__init__.py').read_text())
VERSION = next(ast.literal_eval(node.value) for node in module.body
               if isinstance(node, ast.Assign)
               and any(isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets))
output = ROOT / 'dist'
output.mkdir(exist_ok=True)
archive = output / f'token-summary-{VERSION}-skill.zip'
with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as package:
    for path in sorted(SKILL.rglob('*')):
        if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
            if path.is_symlink():
                raise ValueError('Symlinks cannot be packaged')
            package.write(path, Path('token-summary') / path.relative_to(SKILL))
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
(output / 'SHA256SUMS').write_text(f'{digest}  {archive.name}\n')
print(archive)
print(digest)
