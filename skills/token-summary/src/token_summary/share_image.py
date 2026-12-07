"""Exact, offline image composition. No personal data leaves the renderer."""
from functools import lru_cache
from pathlib import Path


def compact(n, digits=2):
    if n is None:
        return '暂不可用'
    if n >= 100_000_000:
        return f'{n / 100_000_000:.{digits}f} 亿'
    if n >= 10_000:
        return f'{n / 10_000:.{digits}f} 万'
    return f'{n:,}'


def duration_label(ms):
    if ms is None:
        return '暂无记录'
    minutes = ms // 60000
    return f'{minutes // 60:,} 小时 {minutes % 60:02d} 分'


def render_share(report, path):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError('PNG 导出需要 Pillow，请先运行插件 scripts/setup_runtime.py。') from exc
    font_path = Path(__file__).resolve().parents[2] / 'assets/fonts/NotoSansSC.ttf'
    @lru_cache(maxsize=64)
    def font(size, weight=400):
        face = ImageFont.truetype(str(font_path), size)
        face.set_variation_by_axes([weight])
        return face
    # An editorial poster, composed from exact data rather than generated text.
    # The warm paper panel singles out the most substantial piece of work.
    im = Image.new('RGB', (1080, 1440), '#191B1A')
    d = ImageDraw.Draw(im)
    ink, muted, line = '#F3F0E7', '#AAAFA9', '#414641'
    accent, paper, paper_ink = '#EDAA7F', '#EAE7DD', '#252A26'

    def text(x, y, value, size=28, color=ink, weight=400, max_width=None, right=False):
        value = ' '.join(str(value).split())
        while max_width and d.textlength(value, font=font(size, weight)) > max_width and size > 16:
            size -= 1
        d.text((x, y), value, font=font(size, weight), fill=color, anchor='rt' if right else 'lt')

    def lines(value, size, width, limit):
        result, current = [], ''
        for char in ' '.join(str(value).split()):
            if d.textlength(current + char, font=font(size, 500)) > width:
                result.append(current)
                current = char
            else:
                current += char
        if current:
            result.append(current)
        if len(result) > limit:
            result = result[:limit]
            while d.textlength(result[-1] + '…', font=font(size, 500)) > width:
                result[-1] = result[-1][:-1]
            result[-1] += '…'
        return result

    # Reuse the plugin's three-bar symbol, without adding decorative data charts.
    for i, height in enumerate((12, 22, 32)):
        d.rounded_rectangle((64 + i * 13, 88 - height, 72 + i * 13, 88), radius=3, fill=accent)
    text(120, 56, 'token summary', 30, weight=600)
    text(1016, 64, report['as_of'].replace('-', '.'), 22, muted, right=True)
    d.line((64, 116, 1016, 116), fill=line, width=1)

    text(64, 160, '我的 Codex 创作足迹', 52, weight=650)
    text(64, 256, '累计使用 Token 数', 25, muted, 500)
    text(1016, 261, 'TOKEN USAGE', 18, muted, 500, right=True)
    amount = compact(report['lifetime_tokens'], digits=1).split(' ')
    value, unit = amount[0], amount[1] if len(amount) > 1 else ''
    size = 166
    unit_width = d.textlength(unit, font=font(64, 500)) + (22 if unit else 0)
    while d.textlength(value, font=font(size, 750)) + unit_width > 952 and size > 32:
        size -= 1
    text(57, 310, value, size, weight=750)
    if unit:
        x = 64 + d.textlength(value, font=font(size, 750)) + 22
        # A common visual baseline keeps the Chinese unit subordinate to the number.
        number_box = d.textbbox((57, 310), value, font=font(size, 750), anchor='lt')
        unit_height = d.textbbox((0, 0), unit, font=font(64, 500), anchor='lt')[3]
        text(x, number_box[3] - unit_height - 4, unit, 64, accent, 500)
    exact = f"{report['lifetime_tokens']:,} tokens" if report['lifetime_tokens'] is not None else '未读取到账号用量，请检查 Codex 登录与网络'
    text(64, 488, exact, 26, muted, max_width=580)
    text(1016, 494, 'Codex 账号累计', 22, accent, max_width=330, right=True)
    d.line((64, 544, 1016, 544), fill=line, width=1)

    text(64, 580, '本机累计运行时长', 24, muted)
    text(64, 626, duration_label(report['runtime']['total_ms']), 43, weight=600, max_width=440)
    text(64, 693, '已结束任务 · 重叠区间去重', 20, muted)
    d.line((540, 581, 540, 721), fill=line, width=1)
    text(584, 580, '本周用量 · 账号', 24, muted)
    text(584, 626, compact(report['week']['total_tokens']), 51, accent, 600, 432)
    weekly = report['week']['total_tokens']
    text(584, 693, f'{weekly:,} tokens' if weekly is not None else '账号日记录暂不完整', 22, muted, max_width=432)
    d.line((64, 754, 1016, 754), fill=line, width=1)

    peak = report['peak_day']
    text(64, 791, '用量最高的一天 · 账号', 24, muted)
    peak_date = peak['date'].replace('-', '.') if peak and peak.get('date') else '日期暂不可用'
    if not peak and report.get('account_usage', {}).get('peak_daily_tokens') == 0:
        peak_date = '暂无记录'
    text(64, 838, peak_date, 37, weight=500, max_width=480)
    value = f"{peak['total_tokens']:,}" if peak else '—'
    text(1016, 793, 'TOKENS / DAY', 18, muted, 500, right=True)
    text(1016, 837, value, 43, accent, 600, 510, right=True)

    top = report['top_task']
    if top:
        d.rounded_rectangle((64, 920, 1016, 1134), radius=12, fill=paper)
        text(92, 943, '本机用量最高的任务', 23, '#60675F', 500)
        text(988, 947, '含该任务的子代理用量', 19, '#60675F', right=True)
        for i, row in enumerate(lines(top['title'], 32, 896, 2)):
            text(92, 988 + i * 41, row, 32, paper_ink, 500)
        text(92, 1079, f"{top['total_tokens']:,} tokens", 34, '#80401F', 650, 896)

    if report['keywords']:
        text(64, 1171, '本机高频任务关键词', 23, muted)
        analyzed = report.get('keyword_tasks_analyzed', report['root_tasks'])
        text(1016, 1175, f'分析 {analyzed:,} 个主任务', 20, muted, max_width=430, right=True)
    for i, row in enumerate(report['keywords'][:3]):
        x = 64 + i * 328
        if i:
            d.line((x - 24, 1218, x - 24, 1273), fill=line, width=1)
        text(x, 1216, row['keyword'], 36, ink, 600, 284)
        text(x, 1258, f"{row['task_count']:,} 个任务", 19, accent, 500, 284)

    d.line((64, 1291, 1016, 1291), fill=line, width=1)
    text(64, 1324, '这一年的创作，值得留下。', 30, ink, 550, 952)
    text(64, 1374, '运行时长含等待 · 任务与关键词来自本机记录',18,muted,max_width=952)
    through = report.get('account_usage', {}).get('daily_through')
    note = f'累计、本周、峰值日：Codex 账号统计 · 日记录至 {through}' if through else '账号日统计暂不可用 · 时长、任务与关键词来自本机记录'
    text(64, 1402, note, 18, muted, max_width=952)
    with Path(path).open('xb') as output:
        im.save(output, format='PNG', optimize=True)
