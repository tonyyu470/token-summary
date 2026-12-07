"""Usage-period summaries. Input cache and output reasoning are subsets."""

import csv
import html
import io
import json
from collections import defaultdict
from contextlib import closing
from datetime import datetime, time, timedelta, timezone as utc_timezone
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .collector import FIELDS


def period_bounds(period='7d', timezone='Asia/Shanghai', start_date=None, end_date=None, now=None):
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise ValueError('无效的 IANA 时区') from exc
    now = now or datetime.now(utc_timezone.utc)
    today = now.astimezone(zone).date()
    if start_date is not None or end_date is not None:
        if not start_date or not end_date:
            raise ValueError('自定义日期必须同时提供 start_date 和 end_date')
        period = 'custom'
    if period == 'all':
        return None, None, dict(name='all', timezone=timezone, start_date=None, end_date=None), zone
    end = today
    if period == 'custom':
        try:
            start = datetime.strptime(start_date, '%Y-%m-%d').date()
            end = datetime.strptime(end_date, '%Y-%m-%d').date()
        except (ValueError, TypeError) as exc:
            raise ValueError('日期格式必须为 YYYY-MM-DD') from exc
    elif period == 'today':
        start = today
    elif period == 'yesterday':
        start = end = today - timedelta(days=1)
    elif period == 'week':
        start = today - timedelta(days=today.weekday())
    elif period == 'month':
        start = today.replace(day=1)
    elif period in ('7d', '30d'):
        start = today - timedelta(days=int(period[:-1]) - 1)
    else:
        raise ValueError('period 必须为 today/yesterday/week/month/7d/30d/all/custom')
    if start > end:
        raise ValueError('start_date 不能晚于 end_date')
    begin = int(datetime.combine(start, time.min, zone).timestamp() * 1000)
    finish = int(datetime.combine(end + timedelta(days=1), time.min, zone).timestamp() * 1000)
    return begin, finish, dict(name=period, timezone=timezone,
                              start_date=str(start), end_date=str(end)), zone


def empty_totals():
    return {k: 0 for k in (*FIELDS, 'event_count')}


def add_to(target, row):
    for key in FIELDS:
        target[key] = target.get(key, 0) + (row.get(key) or 0)
    target['event_count'] = target.get('event_count', 0) + row.get('event_count', 1)


def root_for(tid, threads):
    seen = set()
    current = tid
    while current in threads and threads[current].get('parent_id'):
        if current in seen:
            return min(seen)  # Stable, bounded behavior for corrupt cycles.
        seen.add(current)
        current = threads[current]['parent_id']
    return current


def summarize(store, period='7d', timezone='Asia/Shanghai', start_date=None, end_date=None,
              project=None, model=None, top_n=10, refresh=True, now=None):
    begin, finish, selection, zone = period_bounds(period, timezone, start_date, end_date, now)
    if top_n is not None and (type(top_n) is not int or not 1 <= top_n <= 100):
        raise ValueError('top_n 必须为 1–100')
    if type(refresh) is not bool:
        raise ValueError('refresh 必须为布尔值')
    if any(v is not None and not isinstance(v, str) for v in (project, model)):
        raise ValueError('project 和 model 必须为字符串')
    sync = store.sync() if refresh else store.status()['last_sync']
    totals = empty_totals()
    daily = defaultdict(empty_totals)
    projects = defaultdict(empty_totals)
    models = defaultdict(empty_totals)
    tasks = {}
    with closing(store.connect()) as db:
        threads = {r['id']: dict(r) for r in db.execute('SELECT * FROM threads')}
        roots = {tid: root_for(tid, threads) for tid in threads}
        selected = {tid for tid, t in threads.items()
                    if not project or project.casefold() in t['project'].casefold()}
        members = defaultdict(list)
        for tid in selected:
            members[roots[tid]].append(tid)
        for root, tids in members.items():
            metadata = threads.get(root) or threads[tids[0]]
            tasks[root] = dict(id=root, title=metadata['title'] if root in threads else '缺失主任务 ' + root[:8],
                               project=metadata['project'], thread_count=len(tids),
                               subagent_count=sum(threads[t]['is_subagent'] for t in tids),
                               archived=bool(metadata['archived']), **empty_totals())
        query = 'SELECT * FROM events'
        clauses, args = [], []
        if begin is not None:
            clauses += ['at_ms>=?', 'at_ms<?', 'date_known=1']
            args += [begin, finish]
        if model:
            clauses.append('model=?')
            args.append(model)
        if clauses:
            query += ' WHERE ' + ' AND '.join(clauses)
        for raw in db.execute(query, args):
            row = dict(raw)
            tid = row['thread_id']
            if tid not in selected:
                continue
            date = datetime.fromtimestamp(row['at_ms'] / 1000, utc_timezone.utc).astimezone(zone).date().isoformat()
            add_to(totals, row)
            if row['date_known']:
                add_to(daily[date], row)
            add_to(projects[threads[tid]['project']], row)
            add_to(models[row['model'] or 'unknown'], row)
            add_to(tasks[roots[tid]], row)
        observed = {r[0]: r[1] for r in db.execute('SELECT thread_id,SUM(total_tokens) FROM events GROUP BY thread_id')}
        states_by_thread = defaultdict(list)
        for raw in db.execute('SELECT thread_id,parser_state FROM files'):
            states_by_thread[raw[0]].append(json.loads(raw[1]))
        measured_undated = sum(r[1] for r in db.execute(
            'SELECT thread_id,SUM(total_tokens) FROM events WHERE date_known=0' +
            (' AND model=?' if model else '') + ' GROUP BY thread_id', [model] if model else [])
                              if r[0] in selected)
        undated = measured_undated
        snapshot_undated = 0
        unverified = 0
        gap_threads = 0
        for tid in selected:
            t = threads[tid]
            states_for_thread = states_by_thread[tid]
            inherited = max((s.get('inherited_baseline', 0) for s in states_for_thread), default=0)
            gap = max(0, t['snapshot_tokens'] - inherited - observed.get(tid, 0))
            if (t['is_subagent'] or any(s.get('forked') for s in states_for_thread)) and not inherited:
                unverified += gap
                continue  # An unproven child/fork snapshot may contain parent usage.
            if gap and (not model or model == 'unknown'):
                gap_threads += 1
                undated += gap
                snapshot_undated += gap
                if begin is None:
                    row = dict(total_tokens=gap, event_count=0)
                    add_to(totals, row)
                    add_to(projects[t['project']], row)
                    add_to(models['unknown'], row)
                    add_to(tasks[roots[tid]], row)
        states = [s for states in states_by_thread.values() for s in states]
        time_range = db.execute('SELECT MIN(at_ms),MAX(at_ms) FROM events').fetchone()
    totals['uncached_input_tokens'] = max(0, totals['input_tokens'] - totals['cached_input_tokens'])
    totals['cache_hit_rate'] = round(totals['cached_input_tokens'] / totals['input_tokens'], 4) if totals['input_tokens'] else None
    ranked = sorted(tasks.values(), key=lambda t: (-t['total_tokens'], t['title'], t['id']))
    if begin is not None or model:
        ranked = [t for t in ranked if t['total_tokens'] > 0]
    warnings = list((sync or {}).get('warnings', []))
    if not threads:
        warnings.append('未发现可统计的本机 Codex 任务。')
    if undated:
        warnings.append('部分旧日志时间不可核实或快照缺少明细；日期报表排除无可靠日期的 token，全部历史报告单独标注。')
    if unverified:
        warnings.append('部分子代理/分支快照可能继承父任务计数，无法核实的差额未加入总量。')
    resets = sum(s.get('counter_resets', 0) for s in states)
    invalid = sum(s.get('invalid_events', 0) for s in states)
    if resets:
        warnings.append(f'旧日志出现 {resets} 次累计计数回退，已改用对应请求的 last_token_usage。')
    if invalid:
        warnings.append(f'跳过 {invalid} 条无效用量记录，明细可能不完整。')
    return dict(
        generated_at=datetime.now(utc_timezone.utc).isoformat(), period=selection,
        scope=dict(kind='local_recoverable', label='本机可恢复记录',
                   account_profile_equivalent=False,
                   description='由本机日志和任务索引恢复，不是 Codex 个人资料页的账号服务端累计统计。未保存在本机的数据无法在此补齐。'),
        filters=dict(project=project, model=model), totals=totals,
        inventory=dict(root_tasks=sum(not threads.get(root, {}).get('is_subagent', 0) for root in members), threads=len(selected),
                       subagent_threads=sum(threads[t]['is_subagent'] for t in selected),
                       unlinked_agent_groups=sum(bool(threads.get(root, {}).get('is_subagent', 0)) for root in members),
                       tasks_with_usage=sum(t['total_tokens'] > 0 for t in ranked)),
        coverage=dict(undated_tokens=undated, undated_tokens_included=undated if begin is None else 0,
                      undated_tokens_excluded=undated if begin is not None else 0,
                      measured_undated_tokens=measured_undated, snapshot_only_tokens=snapshot_undated,
                      unverified_snapshot_tokens=unverified,
                      threads_with_snapshot_gap=gap_threads,
                      source_missing_threads=sum(not threads[t]['source_available'] for t in selected),
                      counter_resets=resets, invalid_events=invalid,
                      first_event_ms=time_range[0], last_event_ms=time_range[1]),
        daily=[dict(date=k, **v) for k, v in sorted(daily.items())],
        by_project=[dict(project=k, **v) for k, v in sorted(projects.items(), key=lambda x: -x[1]['total_tokens'])],
        by_model=[dict(model=k, **v) for k, v in sorted(models.items(), key=lambda x: -x[1]['total_tokens'])],
        top_tasks=ranked[:top_n] if top_n is not None else ranked,
        warnings=warnings, last_sync=sync,
        methodology='仅统计本机可恢复记录，不等同于 Codex 个人资料页的账号累计。按本机请求用量记录去重；旧日志在请求记录格式出现前采用累计增量。缓存输入属于输入，推理输出属于输出。根任务包含子代理。用量不代表账单金额或剩余额度。')


def md_escape(value):
    return str(value).replace('\\', '\\\\').replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')


def markdown_report(report):
    p, t, i = report['period'], report['totals'], report['inventory']
    dates = '本机可恢复的全部历史' if p['name'] == 'all' else f"{p['start_date']} 至 {p['end_date']}"
    rows = ['# token summary', '', f"统计范围：{dates}（{p['timezone']}）", '',
            f"本机 token：**{t['total_tokens']:,}**；有用量任务：**{i['tasks_with_usage']}**；本机根任务：{i['root_tasks']}。", '',
            '| 指标 | Token |', '| --- | ---: |',
            f"| 输入 | {t['input_tokens']:,} |", f"| 其中缓存输入 | {t['cached_input_tokens']:,} |",
            f"| 输出 | {t['output_tokens']:,} |", f"| 其中推理输出 | {t['reasoning_output_tokens']:,} |", '',
            '## 任务用量', '', '| 任务 | Token | 子代理数 |', '| --- | ---: | ---: |']
    rows += [f"| {md_escape(r['title'])} | {r['total_tokens']:,} | {r['subagent_count']} |" for r in report['top_tasks']]
    for heading, key, label in [('每日用量', 'daily', 'date'), ('项目分布', 'by_project', 'project'), ('模型分布', 'by_model', 'model')]:
        rows += ['', '## ' + heading, '', '| 名称 | Token |', '| --- | ---: |']
        rows += [f"| {md_escape(r[label])} | {r['total_tokens']:,} |" for r in report[key]]
    rows += ['', '## 统计口径', '', report['methodology'], '',
             f"缺少日期明细：{report['coverage']['undated_tokens']:,} token；本报告排除 {report['coverage']['undated_tokens_excluded']:,} token。",
             f"同步时间：{(report.get('last_sync') or {}).get('synced_at', '尚未同步')}。"]
    rows += [''] + ['- ' + str(w) for w in report['warnings']]
    return '\n'.join(rows) + '\n'


def html_report(report):
    e = html.escape
    t = report['totals']
    def table(rows, key):
        maximum = max((r['total_tokens'] for r in rows), default=1) or 1
        return ''.join('<tr><td>' + e(str(r[key])) + '</td><td class="num">' +
                       f"{r['total_tokens']:,}" + '</td><td class="barcell"><div class="bar" style="width:' +
                       f"{r['total_tokens'] / maximum * 100:.2f}%" + '"></div></td></tr>' for r in rows)
    p = report['period']
    dates = '本机可恢复的全部历史' if p['name'] == 'all' else f"{p['start_date']} — {p['end_date']}"
    sections = ''.join('<section><h2>' + title + '</h2><table>' + table(report[key], label) + '</table></section>'
                       for title, key, label in [('任务用量', 'top_tasks', 'title'), ('每日用量', 'daily', 'date'),
                                                ('项目分布', 'by_project', 'project'), ('模型分布', 'by_model', 'model')])
    warnings = ''.join('<li>' + e(str(w)) + '</li>' for w in report['warnings'])
    cards = ''.join('<div class="card"><span>' + title + '</span><strong>' + value + '</strong></div>' for title, value in [
        ('本机 token', f"{t['total_tokens']:,}"), ('输入 token', f"{t['input_tokens']:,}"),
        ('输出 token', f"{t['output_tokens']:,}"), ('有用量任务', str(report['inventory']['tasks_with_usage']))])
    return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>token summary</title><style>
*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#1b2540;font:15px/1.65 -apple-system,BlinkMacSystemFont,sans-serif}
main{max-width:1120px;margin:48px auto;padding:0 24px}h1{font-size:40px;margin:0;letter-spacing:-1px}p,.sub{color:#5a6580}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin:28px 0}.card,section{background:white;border:1px solid #e3e7ef;border-radius:16px;padding:22px}
.card span{display:block;color:#65718b}.card strong{display:block;font-size:27px;margin-top:8px}section{margin:20px 0}h2{font-size:19px;margin:0 0 16px}
table{width:100%;border-collapse:collapse;table-layout:fixed}td{padding:12px 8px;border-bottom:1px solid #edf0f5;overflow-wrap:anywhere}td:first-child{width:62%}
.num{text-align:right;font-variant-numeric:tabular-nums}.barcell{width:15%}.bar{height:7px;background:#5573e8;border-radius:6px}
footer{font-size:13px;color:#65718b;margin-top:28px}@media(max-width:720px){.cards{grid-template-columns:repeat(2,1fr)}.card strong{font-size:21px}.barcell{display:none}td:first-child{width:70%}}
</style><main><div class="sub">CODEX · LOCAL USAGE</div><h1>token summary</h1><p>''' + e(dates + ' · ' + p['timezone']) + '</p><div class="cards">' + cards + '</div>' + sections + '<footer>' + e(report['methodology']) + '<p>缺少日期明细：' + str(report['coverage']['undated_tokens']) + ' token；本报告排除：' + str(report['coverage']['undated_tokens_excluded']) + ' token。</p><ul>' + warnings + '</ul></footer></main></html>'


def export_report(store, format='markdown', **kwargs):
    if format not in ('markdown', 'json', 'csv', 'html'):
        raise ValueError('format 必须为 markdown/json/csv/html')
    report = store.summary(**kwargs)
    if format == 'markdown':
        content, ext = markdown_report(report), 'md'
    elif format == 'json':
        content, ext = json.dumps(report, ensure_ascii=False, indent=2), 'json'
    elif format == 'html':
        content, ext = html_report(report), 'html'
    else:
        output = io.StringIO(newline='')
        fields = ['title', 'id', 'project', 'total_tokens', 'input_tokens', 'cached_input_tokens',
                  'output_tokens', 'reasoning_output_tokens', 'subagent_count']
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for row in report['top_tasks']:
            safe = {k: ("'" + v if isinstance(v, str) and v.lstrip().startswith(('=', '+', '-', '@')) else v)
                    for k, v in row.items()}
            writer.writerow(safe)
        content, ext = '\ufeff' + output.getvalue(), 'csv'
    folder = store.data / 'reports'
    folder.mkdir(exist_ok=True, mode=0o700)
    filename = 'token-summary-' + datetime.now(utc_timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid4().hex[:8] + '.' + ext
    path = folder / filename
    with path.open('x', encoding='utf-8', newline='') as handle:
        handle.write(content)
    path.chmod(0o600)
    return dict(path=str(path.resolve()), format=format, total_tokens=report['totals']['total_tokens'],
                period=report['period'], warnings=report['warnings'])
