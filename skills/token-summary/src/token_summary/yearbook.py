"""Source-aware annual summaries; record coverage is never promoted to account history."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone as utc_timezone
import json
import hashlib
from pathlib import Path
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from .account_usage import read_account_usage
from .platform_data import PLATFORMS, PlatformLedger
from .report import period_bounds
from .share import clean_title

NAMES = dict(codex='Codex', workbuddy='WorkBuddy', trae='TRAE', cursor='Cursor')
SITE = 'https://token-summary.f6pr65vjw5.chatgpt.site'
# Public labels intentionally describe work categories, never client names or secrets.
TOPICS = {
    '视频': ('视频', '短片', 'video', '剪辑', '口播'),
    '自动化': ('自动化', 'automation', '工作流', 'workflow'),
    '数据分析': ('数据', '分析', '报表', 'excel', 'csv', '指标'),
    '网站': ('网站', '网页', 'web', '前端', 'html'),
    '插件': ('插件', 'plugin', 'skill', '技能'),
    '演示文稿': ('ppt', '幻灯片', '演示文稿', 'slides'),
    '调研': ('调研', '研究', 'research', '检索'),
    '设计': ('设计', '海报', '图片', '配图', '封面', 'design'),
    '写作': ('文案', '写作', '文章', '故事', '脚本', 'writing'),
    '编程': ('编程', '代码', '开发', '修复', 'debug', 'api'),
    '投放': ('投放', '广告', '营销', '广告素材'),
    '学习': ('学习', '教程', '课程', '复习'),
}


def topics(title):
    title = clean_title(title).casefold()
    return [topic for topic, aliases in TOPICS.items() if any(alias in title for alias in aliases)]


def _period(year, timezone, now):
    zone = ZoneInfo(timezone)
    today = now.astimezone(zone).date()
    year = today.year if year is None else year
    if type(year) is not int or not 2000 <= year <= today.year:
        raise ValueError('year 必须是 2000 至当前年份之间的整数')
    end = min(date(year, 12, 31), today)
    begin_ms, end_ms, _, _ = period_bounds('custom', timezone, f'{year}-01-01', str(end), now)
    return year, zone, end, begin_ms, end_ms


def _streak(days):
    longest = run = 0
    previous = None
    for value in sorted(set(days)):
        day = date.fromisoformat(value)
        run = run + 1 if previous and day - previous == timedelta(days=1) else 1
        longest = max(longest, run)
        previous = day
    return longest


def _runtime(store, begin, end):
    intervals = []
    with closing(store.connect()) as db:
        for start, finish in db.execute("SELECT start_ms,end_ms FROM runtime_intervals WHERE reason='valid'"):
            start, finish = max(begin, start), min(end, finish)
            if start < finish:
                intervals.append((start, finish))
    merged = []
    for start, finish in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(finish, merged[-1][1])
        else:
            merged.append([start, finish])
    return dict(total_ms=sum(b-a for a, b in merged) if merged else None,
                source='codex_local', valid_intervals=len(intervals),
                label='Codex 可核实运行时长', methodology='年度内已结束运行区间取并集，含等待；不等于人工工时。')


def _codex(store, year, zone, end, refresh, now):
    local = store.summary(period='custom', start_date=f'{year}-01-01', end_date=str(end),
                          timezone=str(zone), top_n=None, refresh=refresh)
    all_local = store.summary(period='all', timezone=str(zone), top_n=None, refresh=False)
    account = read_account_usage(store.home)
    lifetime, buckets = account.get('lifetime_tokens'), account.get('daily')
    complete = (buckets is not None and lifetime is not None and
                sum(d['total_tokens'] for d in buckets) == lifetime)
    annual_days = [d for d in buckets or [] if f'{year}-01-01' <= d['date'] <= str(end)]
    # Service dates are retained, not silently shifted to the user's timezone.
    account_annual = sum(d['total_tokens'] for d in annual_days) if complete else None
    raw_sync_warnings = set((local.get('last_sync') or {}).get('warnings', []))
    warnings = [w for w in local['warnings'] if w not in raw_sync_warnings] + list(account.get('warnings', []))
    if raw_sync_warnings:
        warnings.append(f'Codex 本机日志读取存在 {len(raw_sync_warnings)} 项异常，覆盖范围可能不完整；文件名与底层错误已从分享报告隐藏。')
    if account.get('error'):
        warnings.append(account['error'])
    if not complete:
        warnings.append('Codex 账号日记录未与累计核对一致，年度账号用量暂不可用。')
    with closing(store.connect()) as db:
        agents = {r[0] for r in db.execute('SELECT id FROM threads WHERE is_subagent=1')}
        from .report import root_for
        threads = {r['id']: dict(r) for r in db.execute('SELECT * FROM threads')}
        task_days = defaultdict(set)
        for tid, at in db.execute('SELECT thread_id,at_ms FROM events WHERE date_known=1 AND total_tokens>0'):
            day = datetime.fromtimestamp(at / 1000, utc_timezone.utc).astimezone(zone).date().isoformat()
            if f'{year}-01-01' <= day <= str(end):
                task_days[root_for(tid, threads)].add(day)
    tasks = [dict(key='codex:default:' + t['id'], platform='codex', title=t['title'],
                  total_tokens=t['total_tokens'], days=sorted(task_days[t['id']]))
             for t in local['top_tasks'] if t['id'] not in agents and t['total_tokens'] > 0]
    return dict(platform='codex', name='Codex', source='codex_account_and_local',
                status='available' if lifetime is not None else 'partial',
                lifetime_tokens=lifetime, annual_tokens=account_annual,
                account_fetched_at=account.get('fetched_at') or now.isoformat(),
                recorded_tokens=all_local['totals']['total_tokens'],
                annual_recorded_tokens=local['totals']['total_tokens'],
                date_basis='codex_service_dates', daily_complete=complete,
                daily=annual_days if complete else None,
                daily_through=account.get('daily_through'),
                record_days=[r['date'] for r in local['daily'] if r['total_tokens'] > 0],
                record_start=all_local['daily'][0]['date'] if all_local['daily'] else None,
                record_end=all_local['daily'][-1]['date'] if all_local['daily'] else None,
                undated_tokens=all_local['coverage']['undated_tokens'],
                warnings=warnings), tasks


def _external(platform, datasets, year, zone, end):
    rows = [d for d in datasets if d['platform'] == platform]
    total, annual, undated = 0, 0, 0
    days, task_rows, warnings, all_days = set(), [], [], set()
    session_tokens = 0
    dated_record_count = 0
    orphan_tokens = 0
    for dataset in rows:
        titles = {t['id']: t['title'] for t in dataset['tasks']}
        agents = {t['id'] for t in dataset['tasks'] if t.get('is_agent')}
        tasks = {}
        for r in dataset['records']:
            total += r['total_tokens']
            if r.get('granularity') == 'session_snapshot':
                session_tokens += r['total_tokens']
                continue  # A session start cannot date its entire token history.
            if not r['at']:
                undated += r['total_tokens']
                continue
            day = datetime.fromisoformat(r['at']).astimezone(zone).date().isoformat()
            dated_record_count += 1
            all_days.add(day)
            if not f'{year}-01-01' <= day <= str(end):
                continue
            annual += r['total_tokens']
            if r['total_tokens'] <= 0:
                continue
            days.add(day)
            if not r.get('task_known',True):
                continue  # Usage rows without conversation identity are not tasks.
            if r['task_id'] in agents:
                orphan_tokens += r['total_tokens']
                continue
            key = platform + ':' + hashlib.sha256((dataset['account']+'\0'+r['task_id']).encode()).hexdigest()[:32]
            task = tasks.setdefault(key, dict(key=key, platform=platform,
                title=titles.get(r['task_id'], '未命名任务'), total_tokens=0, days=set()))
            task['total_tokens'] += r['total_tokens']
            task['days'].add(day)
        for task in tasks.values():
            task['days'] = sorted(task['days'])
            task_rows.append(task)
        warnings.extend(dataset.get('warnings', []))
    warnings.append(f'{NAMES[platform]} 仅统计已读取/导入记录，无法证明账号完整历史；账号累计与完整年度用量暂不可用。')
    if session_tokens:
        warnings.append(f'{NAMES[platform]} 有 {session_tokens:,} Token 来自整会话快照，无法归入某一年或某一天，已排除年度/活跃日统计。')
    if orphan_tokens:
        warnings.append(f'{NAMES[platform]} 有 {orphan_tokens:,} Token 来自无法归属主任务的子代理，计入记录用量，但不参与代表作和关键词。')
    return dict(platform=platform, name=NAMES[platform], source=','.join(sorted({d['source'] for d in rows})) or 'not_connected',
                status='partial' if rows else 'unavailable', lifetime_tokens=None, annual_tokens=None,
                recorded_tokens=total if rows else None,
                annual_recorded_tokens=annual if dated_record_count else None,
                date_basis=str(zone), daily_complete=False, daily=None, daily_through=None,
                record_days=sorted(days), record_start=min(all_days, default=None),
                record_end=max(all_days, default=None), undated_tokens=undated,
                session_snapshot_tokens=session_tokens,
                warnings=list(dict.fromkeys(warnings))), task_rows


def year_summary(store, year=None, platforms='auto', timezone='Asia/Shanghai', refresh=True,
                 private=True, now=None):
    now = now or datetime.now(utc_timezone.utc)
    year, zone, end, begin, finish = _period(year, timezone, now)
    if type(private) is not bool or type(refresh) is not bool:
        raise ValueError('private / refresh 必须为布尔值')
    if not isinstance(platforms, str):
        raise ValueError('platforms 必须为 auto/all 或逗号分隔平台名')
    requested = list(PLATFORMS) if platforms in ('auto', 'all') else list(dict.fromkeys(platforms.split(',')))
    if not requested or any(p not in PLATFORMS for p in requested):
        raise ValueError('platforms 仅支持 codex,workbuddy,trae,cursor')
    ledger = PlatformLedger(store.data)
    # Automatic collection only uses the adapters' read-only supported roots.
    scan_warnings = defaultdict(list)
    existing_datasets = ledger.datasets(requested)
    if refresh:
        for platform in ('workbuddy', 'trae', 'cursor'):
            if platform not in requested:
                continue
            if any(d['platform']==platform and d['account']!='default' for d in existing_datasets):
                scan_warnings[platform].append(f'{NAMES[platform]} 已使用自定义账号别名；本次使用已导入记录，请用相同别名再次导入以更新，避免自动重复计入。')
                continue
            try:
                if platform == 'workbuddy':
                    from .workbuddy import read_workbuddy
                    found = read_workbuddy()
                elif platform == 'trae':
                    from .trae import read_trae
                    found = read_trae(store.data / 'imports' / 'trae')
                else:
                    from .cursor import read_cursor
                    found = read_cursor(store.data / 'imports' / 'cursor')
                scan_warnings[platform].extend(found.get('warnings', []))
                if found.get('records') or any(found.get('diagnostics', {}).get(k) for k in ('rejected_record_ids','rejected_task_ids')):
                    ledger.ingest(found)
            except (OSError, ValueError, ImportError):
                scan_warnings[platform].append(f'{NAMES[platform]} 本地读取未完成，保留此前无冲突的已导入记录，请核验数据格式。')
    datasets = ledger.datasets(requested)
    if platforms == 'auto':
        present = {d['platform'] for d in datasets}
        has_codex = (store.status()['threads'] > 0 or any(store.home.glob('state_*.sqlite')) or
                     any((store.home / folder).is_dir() and next((store.home / folder).rglob('*.jsonl*'),None)
                         for folder in ('sessions','archived_sessions')))
        if has_codex:
            present.add('codex')
        requested = [p for p in PLATFORMS if p in present]
    platforms_out, raw_tasks = [], []
    for platform in requested:
        if platform == 'codex':
            summary, tasks = _codex(store, year, zone, end, refresh, now)
        else:
            summary, tasks = _external(platform, datasets, year, zone, end)
        platforms_out.append(summary)
        raw_tasks.extend(tasks)
    full_lifetime = bool(platforms_out) and all(p['lifetime_tokens'] is not None for p in platforms_out)
    full_year = bool(platforms_out) and all(p['annual_tokens'] is not None for p in platforms_out)
    lifetime = sum(p['lifetime_tokens'] for p in platforms_out) if full_lifetime else None
    annual = sum(p['annual_tokens'] for p in platforms_out) if full_year else None
    account_days = defaultdict(int)
    if full_year:
        for p in platforms_out:
            for row in p['daily'] or []:
                account_days[row['date']] += row['total_tokens']
    peak = next((dict(date=day, total_tokens=count) for day, count in
                 sorted(account_days.items(), key=lambda pair: (-pair[1], pair[0])) if count > 0), None)
    months = defaultdict(int)
    for day, count in account_days.items():
        months[day[:7]] += count
    peak_month = next((dict(month=month, total_tokens=count) for month, count in
                      sorted(months.items(), key=lambda pair: (-pair[1], pair[0])) if count > 0), None)
    recorded_days = sorted({day for p in platforms_out for day in p['record_days']})
    counts = Counter(topic for task in raw_tasks for topic in set(topics(task['title'])))
    keywords = [dict(keyword=key, task_count=count) for key, count in
                sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:3]]
    selection = ledger.selection(year)
    public_tasks = []
    for task in raw_tasks:
        categories = topics(task['title'])
        title = clean_title(task['title']) if not private else (categories[0] + '相关创作' if categories else '我的创作任务')
        if selection and selection['key'] == task['key'] and selection.get('public_title'):
            title = selection['public_title']
        public_tasks.append(dict(key=task['key'], platform=task['platform'], title=title,
                                 total_tokens=task['total_tokens'], active_days=len(task['days']),
                                 first_date=min(task['days'], default=None),
                                 last_date=max(task['days'], default=None), topics=categories))
    candidates = sorted(public_tasks, key=lambda t: (-t['active_days'], -t['total_tokens'], t['key']))
    ledger.remember_candidates(year, [t['key'] for t in candidates])
    chosen = next((t for t in candidates if selection and t['key'] == selection['key']), None)
    representative = dict(chosen, status='selected') if chosen else (
        dict(candidates[0], status='suggested') if candidates else None)
    top = min(public_tasks, key=lambda t: (-t['total_tokens'], t['key'])) if public_tasks else None
    role = None
    if len(raw_tasks) >= 3 and keywords:
        leading = keywords[0]
        labels = {'视频':'内容创作者','写作':'内容创作者','设计':'视觉创作者',
                  '网站':'产品搭建者','插件':'工具搭建者','自动化':'工具搭建者',
                  '编程':'问题解决者','调研':'研究探索者','数据分析':'数据探索者',
                  '投放':'增长探索者','学习':'持续学习者','演示文稿':'表达创作者'}
        role = dict(label=labels[leading['keyword']], evidence=f"{leading['task_count']} 个年度任务涉及{leading['keyword']}")
    warnings = list(dict.fromkeys([w for p in requested for w in scan_warnings[p]] +
                                 [w for p in platforms_out for w in p['warnings']]))
    if not requested:
        warnings.append('未发现可用数据，请选择 Codex 账号统计或导入 WorkBuddy / TRAE / Cursor 用量记录。')
    fetched = [p['account_fetched_at'] for p in platforms_out if p.get('account_fetched_at')]
    lifetime_as_of = min((datetime.fromisoformat(t.replace('Z','+00:00')).astimezone(zone).date().isoformat()
                          for t in fetched), default=now.astimezone(zone).date().isoformat())
    return dict(schema_version=3, report_type='yearbook', year=year, as_of=str(end),
                generated_at=now.isoformat(), timezone=str(zone), private=private,
                period=dict(start_date=f'{year}-01-01', end_date=str(end)),
                platforms=platforms_out, lifetime_tokens=lifetime, annual_tokens=annual,
                lifetime_as_of=lifetime_as_of,
                aggregate_scope='all_selected_accounts' if full_lifetime else 'unavailable_incomplete_accounts',
                annual_scope='account_service_dates' if full_year else 'unavailable_incomplete_accounts',
                activity=dict(recorded_active_days=len(recorded_days),
                              longest_recorded_streak=_streak(recorded_days), days=recorded_days,
                              first_recorded_date=min(recorded_days, default=None),
                              source='dated_usage_records', includes_automation=True),
                runtime=_runtime(store, begin, finish) if 'codex' in requested else dict(total_ms=None, source=None),
                peak_day=peak, peak_month=peak_month, top_task=top,
                representative=representative, candidates=candidates,
                keywords=keywords, keyword_tasks_analyzed=len(raw_tasks), identity=role,
                keyword_method='仅按年度主任务标题匹配公开工作主题，同义词归一、每任务每主题一次；不输出客户名或自由文本词。',
                warnings=warnings, marketplace_status='pending', site=SITE,
                cta='')


def select_work(store, year, task_key, public_title=None):
    if type(year) is not int or not 2000 <= year <= 9999:
        raise ValueError('year 必须为有效年份')
    return PlatformLedger(store.data).select(year, task_key, public_title)


def export_yearbook(store, year=None, platforms='auto', timezone='Asia/Shanghai', refresh=True,
                    private=True, theme='rhythm', now=None):
    from .yearbook_image import render_yearbook, THEMES, ALL_THEMES
    if theme not in ALL_THEMES:
        raise ValueError('theme 必须为 rhythm / collection / echo；兼容 ink / paper / orbit')
    report = year_summary(store, year, platforms, timezone, refresh, private, now)
    from .yearbook_html import render_html
    folder = store.data / 'reports'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    stem = f'token-summary-{report["year"]}-{theme}-' + uuid4().hex[:10]
    paths = {fmt: folder / f'{stem}.{fmt}' for fmt in ('png', 'json', 'html')}
    rendered={style:render_yearbook(report,theme=style) for style in dict.fromkeys([*THEMES,theme])}
    styles=[]
    for style,image in rendered.items():
        path=paths['png'] if style==theme else folder/f'{stem}-{style}.png'
        with path.open('xb') as output:output.write(image)
        path.chmod(0o600)
        if style in THEMES:
            styles.append(dict(theme=style,label=THEMES[style],path=str(path)))
    paths['json'].write_text(json.dumps(report, ensure_ascii=False, indent=2))
    paths['html'].write_text(render_html(report, theme, initial_images=rendered), encoding='utf-8')
    for path in paths.values():
        path.chmod(0o600)
    return dict(path=str(paths['png']), data_path=str(paths['json']), review_path=str(paths['html']),
                width=1080, height=1440, theme=theme, styles=styles, summary=report)
