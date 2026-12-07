"""First-use checks without reading credentials, changing login, or importing data.

Codex owns its authentication check. Only classified status leaves this module;
CLI output may contain an email, workspace ID, or partially displayed API key.
External platforms require readable records, not a new plugin OAuth connection.
"""
from contextlib import closing
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess

from .platform_data import PLATFORMS

_LOGIN_TIMEOUT_SECONDS = 3

_CODEX_STEPS = {
    'ready': ['可继续读取 Codex 账号用量；账号权限、网络和服务端支持仍以实际查询结果为准。'],
    'login_required': ['在本插件使用的同一 CODEX_HOME 下运行官方 codex login，完成浏览器登录后重新检查。'],
    'api_key_unsupported': ['当前认证方式不支持本插件的 ChatGPT 账号累计查询；仍可分析已有本机记录。',
                            '如需账号累计，请在官方 Codex 中使用有权限的 ChatGPT 账号登录；不要向插件提供 API key。'],
    'cli_missing': ['未发现可调用的 Codex CLI；已有本机记录和其他平台导出仍可继续使用。',
                    '只有需要 Codex 账号累计时，才需自行配置官方 Codex CLI 后重新检查。'],
    'unknown': ['登录状态暂不可判定。请在官方 Codex CLI 检查状态、权限和版本后重试；这不表示未登录。'],
}

_EXTERNAL_STEPS = {
    'workbuddy': ['允许访问 ~/.workbuddy/projects 或 ~/.workbuddy-ai/projects 中的 transcript JSONL。',
                 '已有兼容文件时可用 import_platform_usage 指定本地文件或目录；无需新增 OAuth 或安装应用。'],
    'trae': ['提供本人或已获授权的官方企业用量 JSON，或受支持的明文 chat_turn SQLite 快照。',
             '企业导出由用户或管理员在 TRAE 官方侧处理角色与 statistics:read 授权；插件不接收访问令牌。',
             '用 import_platform_usage 指定文件，或放入本插件数据目录的 imports/trae；已有兼容导出无需安装应用。'],
    'cursor': ['在 Cursor 官方 Dashboard 登录自己的账号，进入 Usage > Export 下载 CSV。',
               '宿主提供浏览器与下载能力时，可让 skill 协助官方网页导出，再自动导入下载文件；需要登录时由本人完成。',
               '用 import_platform_usage 指定 CSV，或放入本插件数据目录的 imports/cursor。',
               '插件只导入本地 CSV，无需新增 OAuth、API key 或 Cursor CLI 登录；已有导出无需安装应用。'],
}


def _classify_codex(completed):
    lines = [line.strip().casefold() for raw in (completed.stdout, completed.stderr)
             for line in (raw or '').splitlines() if line.strip()]
    if completed.returncode == 1 and lines and set(lines) == {'not logged in'}:
        return 'login_required'
    if completed.returncode != 0:
        return 'unknown'
    account_login = any(line in {
        'logged in using chatgpt', 'logged in using access token',
        'logged in using personal access token',
    } for line in lines)
    api_login = any(re.match(r'^(?:logged in using (?:an )?api key|api key configured)(?:$|[ :\-])', line)
                    or line in {'logged in using amazon bedrock api key',
                                'logged in using amazon bedrock aws access keys'} for line in lines)
    if 'logged in using workload identity' in lines:
        account_login = account_login or any(line.startswith('chatgpt principal id:') for line in lines)
        api_login = api_login or any(line.startswith('api service account id:') for line in lines)
    if account_login and api_login:
        return 'unknown'
    if api_login:
        return 'api_key_unsupported'
    return 'ready' if account_login else 'unknown'


def _codex_status(home):
    executable = shutil.which('codex')
    if not executable:
        status = 'cli_missing'
    else:
        env = dict(os.environ)
        env['CODEX_HOME'] = str(Path(home).expanduser().resolve())
        try:
            completed = subprocess.run([executable, 'login', 'status'],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, encoding='utf-8',
                                       errors='replace', timeout=_LOGIN_TIMEOUT_SECONDS,
                                       env=env, check=False)
            status = _classify_codex(completed)
        except (OSError, subprocess.TimeoutExpired):
            status = 'unknown'
    return dict(platform='codex', status=status, access_mode='existing_codex_session',
                source_available=None, source_validation='not_checked',
                next_steps=list(_CODEX_STEPS[status]))


def _imported_platforms(data):
    """Read only platform names from the existing ledger; never create a ledger.

    A checkpointed immutable snapshot avoids SQLite creating sidecar files.
    An active/changing ledger is unknown, not evidence that imports are absent.
    """
    path = data / 'platform-usage.sqlite3'
    try:
        if not path.exists() or path.is_symlink():
            return set(), False
        if any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal')):
            return set(), True
        before = path.stat()
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True,
                                     timeout=1)) as db:
            platforms = {row[0] for row in db.execute('SELECT DISTINCT platform FROM records')
                         if row[0] in PLATFORMS}
        after = path.stat()
        if (any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal')) or
                (before.st_size, before.st_mtime_ns, before.st_ino) !=
                (after.st_size, after.st_mtime_ns, after.st_ino)):
            return set(), True
        return platforms, False
    except (OSError, sqlite3.Error):
        return set(), True


def _has_source(root, suffixes, recursive=False):
    """Inspect file metadata only. The real importer still validates every file."""
    failed = False

    def on_error(_error):
        nonlocal failed
        failed = True

    def candidate(path):
        nonlocal failed
        if path.is_symlink() or path.name.casefold() in ('auth.json', 'storage.json'):
            return False
        if path.suffix.casefold() not in suffixes or not path.is_file():
            return False
        if not os.access(path, os.R_OK):
            failed = True
            return False
        return True

    try:
        if root.is_symlink() or not root.exists():
            return False
        if not root.is_dir():
            return candidate(root) or (None if failed else False)
        if recursive:
            for parent, dirs, files in os.walk(root, followlinks=False, onerror=on_error):
                dirs[:] = [name for name in dirs if name != 'tool-results' and not (Path(parent) / name).is_symlink()]
                if any(candidate(Path(parent) / name) for name in files):
                    return True
        elif any(candidate(path) for path in root.iterdir()):
            return True
    except OSError:
        failed = True
    return None if failed else False


def access_status(store, platforms='all'):
    """Return first-use requirements; no login, install, sync, or credential read.

    `ready` means an existing account login or a readable source was detected,
    not that the official account query succeeded or file contents are valid.
    `all` and `auto` check all supported platforms; missing platforms are optional.
    """
    if not isinstance(platforms, str):
        raise ValueError('platforms 必须为 auto/all 或逗号分隔平台名')
    requested = list(PLATFORMS) if platforms in ('all', 'auto') else list(dict.fromkeys(platforms.split(',')))
    if not requested or any(platform not in PLATFORMS for platform in requested):
        raise ValueError('platforms 仅支持 codex,workbuddy,trae,cursor')
    data = Path(store.data).expanduser().resolve()
    imported, ledger_unknown = _imported_platforms(data) if any(p != 'codex' for p in requested) else (set(), False)
    results = []
    for platform in requested:
        if platform == 'codex':
            results.append(_codex_status(store.home))
            continue
        if platform in imported:
            available, validation = True, 'previously_imported'
        else:
            if platform == 'workbuddy':
                probes = [_has_source(Path.home() / name / 'projects', {'.jsonl'}, recursive=True)
                          for name in ('.workbuddy', '.workbuddy-ai')]
            else:
                suffixes = {'.json', '.db', '.sqlite', '.sqlite3'} if platform == 'trae' else {'.csv'}
                probes = [_has_source(data / 'imports' / platform, suffixes)]
            available = True if True in probes else None if None in probes or ledger_unknown else False
            validation = 'not_checked'
        status = 'ready' if available else 'unknown' if available is None else 'source_required'
        steps = (['已发现本地记录；继续统计时仍会校验导入格式与数据范围。'] if available else
                 ['本地数据可读性暂不可判定，请检查所选数据目录的访问权限后重试。'] if available is None else
                 list(_EXTERNAL_STEPS[platform]))
        results.append(dict(platform=platform, status=status, access_mode='local_files',
                            source_available=available, source_validation=validation,
                            next_steps=steps))
    return dict(status='ok', read_only=True, platforms=results,
                warnings=['安装技能不等于平台登录；普通使用者不需要发布者的开发者认证。',
                          '未发现的应用不必安装；已有兼容导出可直接导入。'])
