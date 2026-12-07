"""Deterministic all-history sharing snapshot and private PNG export."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone as utc_timezone
import json
import logging
import re
from uuid import uuid4

from .report import period_bounds
from .runtime import runtime_summary
from .account_usage import read_account_usage

STOP = set('帮我 请 使用 附带 原始 本次 用户 要求 输出 工作目录 完成 任务 开始 下一步 '
           '制作 生成 创建 设计 分析 评估 规划 调研 梳理 检查 排查 开发 实现 支持 使用 '
           '了解 探索 查找 寻找 部署 安装 修复 优化 制定 告诉 做 哪些 如何 什么 这个 '
           '一下 一个 项目 功能 核心 方案 方向 产品 流程 材料 数据 本机 原生 验收 '
           '的 了 和 与 为 在 是 有 把 并 我 你 to the a an and of in for with create '
           'build make please help summary token codex'.split())
ALIASES = {'短视频': '视频', 'videos': '视频', 'video': '视频', 'skills': 'skill',
           '插件': '插件', 'plugins': '插件', 'plugin': '插件', 'ads': '广告'}
DISPLAY = {'skill': 'Skill', 'ppt': 'PPT', 'api': 'API', 'ai': 'AI', 'web': 'Web'}


def clean_title(value):
    text = str(value)
    if '用户原始要求：' in text:
        text = text.split('用户原始要求：', 1)[1].split('本次任务的输出工作目录', 1)[0]
    text = re.sub(r'https?://\S+|\b[\w.+-]+@[\w.-]+\.[A-Za-z]+', ' ', text)
    text = re.sub(r'(?:[A-Za-z]:[\\/]|/)[\w.\-/\\]+', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()[:300]


def keyword_summary(tasks, data_dir):
    if not tasks:
        return []
    try:
        import jieba
    except ImportError as exc:
        raise RuntimeError('分享图需要本地分词依赖。请先运行插件 scripts/setup_runtime.py。') from exc
    jieba.setLogLevel(logging.ERROR)
    tokenizer = jieba.Tokenizer()
    tokenizer.tmp_dir = str(data_dir)
    counts = Counter()
    for task in tasks:
        words = set()
        for raw in tokenizer.cut(clean_title(task['title']), HMM=False):
            word = raw.strip().casefold()
            word = ALIASES.get(word, word)
            if word in STOP or len(word) < 2 or len(word) > 20:
                continue
            if not re.fullmatch(r'[a-z][a-z0-9]*|[\u3400-\u9fff]+', word):
                continue
            words.add(word)
        counts.update(words)
    return [dict(keyword=DISPLAY.get(word, word), task_count=count)
            for word, count in sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:3]]


def share_summary(store, timezone='Asia/Shanghai', refresh=True, now=None, hide_task_title=False):
    now = now or datetime.now(utc_timezone.utc)
    _, _, week, zone = period_bounds('week', timezone, now=now)
    report = store.summary(period='all', timezone=timezone, top_n=None, refresh=refresh)
    with closing(store.connect()) as db:
        runtime = runtime_summary(db)
        agent_roots = {r[0] for r in db.execute('SELECT id FROM threads WHERE is_subagent=1')}
    tasks = [t for t in report['top_tasks'] if t['id'] not in agent_roots]
    top = next((t for t in tasks if t['total_tokens'] > 0), None)
    keyword_tasks = [t for t in tasks if not (hide_task_title and top and t['id'] == top['id'])]
    account = read_account_usage(store.home)
    daily = account.get('daily')
    lifetime = account.get('lifetime_tokens')
    # A partial daily response must not silently look like a complete week.
    daily_complete = daily is not None and lifetime is not None and sum(
        d['total_tokens'] for d in daily) == lifetime
    weekly = sum(d['total_tokens'] for d in daily
                 if week['start_date'] <= d['date'] <= week['end_date']) if daily_complete else None
    peak_count = account.get('peak_daily_tokens')
    peak_date = min((d['date'] for d in daily or [] if d['total_tokens'] == peak_count), default=None)
    peak = dict(date=peak_date, total_tokens=peak_count, source='codex_account') if peak_count else None
    warnings = list(report['warnings'])
    warnings.extend(account.get('warnings', []))
    if account.get('error'):
        warnings.append(account['error'])
    if not daily_complete:
        warnings.append('账号日记录缺失或未覆盖账号累计，未计算本周用量；不会用本机用量替代。')
    if runtime['threads_without_valid_time'] or runtime['inconsistent_intervals']:
        warnings.append('累计时长仅覆盖可核实的已结束运行区间，部分历史或正在进行的任务未计入。')
    return dict(schema_version=2, generated_at=now.isoformat(), timezone=timezone,
                as_of=now.astimezone(zone).date().isoformat(), lifetime_tokens=lifetime,
                local_lifetime_tokens=report['totals']['total_tokens'], account_usage=account,
                scope=dict(kind='account_and_local', lifetime_tokens='codex_account',
                           week='codex_account', peak_day='codex_account',
                           runtime='local_recoverable', top_task='local_recoverable', keywords='local_recoverable'),
                root_tasks=report['inventory']['root_tasks'],
                week=dict(week, timezone=None, selection_timezone=timezone, total_tokens=weekly,
                          date_basis='codex_service_dates', source='codex_account', daily_complete=daily_complete),
                peak_day=peak,
                top_task=dict(id=top['id'], title=clean_title(top['title']) or '未命名任务',
                              total_tokens=top['total_tokens']) if top else None,
                runtime=runtime, keywords=keyword_summary(keyword_tasks, store.data),
                keyword_tasks_analyzed=len(keyword_tasks),
                keyword_method='仅分析主任务标题；中文分词、停用词及少量同义词归一，每个任务每词最多计一次；并列按词排序。' +
                               ('隐藏的任务不参与关键词分析。' if hide_task_title else ''),
                coverage=report['coverage'], warnings=warnings, cta='', marketplace_status='pending')


def export_share(store, timezone='Asia/Shanghai', refresh=True, hide_task_title=False):
    if type(hide_task_title) is not bool:
        raise ValueError('hide_task_title 必须为布尔值')
    report = share_summary(store, timezone=timezone, refresh=refresh, hide_task_title=hide_task_title)
    if hide_task_title and report['top_task']:
        report['top_task'] = dict(title='任务名称已隐藏', total_tokens=report['top_task']['total_tokens'])
    from .share_image import render_share
    folder = store.data / 'reports'
    folder.mkdir(exist_ok=True, mode=0o700)
    stem = 'token-summary-share-' + datetime.now(utc_timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid4().hex[:8]
    path, data_path = folder / (stem + '.png'), folder / (stem + '.json')
    render_share(report, path)
    path.chmod(0o600)
    with data_path.open('x', encoding='utf-8') as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
    data_path.chmod(0o600)
    return dict(path=str(path.resolve()), data_path=str(data_path.resolve()), format='png',
                width=1080, height=1440, summary=report)
