"""Deterministic share posters: typography and measured data, no generated numbers."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from .share_image import compact

THEMES = dict(rhythm='唱片 · 灵感有回响', collection='邮票 · 把想法慢慢收藏', echo='回声 · 想法的回声')
LEGACY_THEMES = dict(ink='深色足迹', paper='纸本年鉴', orbit='AI 搭档')
ALL_THEMES = {**THEMES, **LEGACY_THEMES}
DEFAULT_THEME = 'rhythm'
ASSETS = Path(__file__).resolve().parents[2] / 'assets'


@lru_cache(maxsize=100)
def font(size, weight=400):
    from PIL import ImageFont
    face = ImageFont.truetype(str(ASSETS / 'fonts/NotoSansSC.ttf'), size)
    face.set_variation_by_axes([weight])
    return face


def hero_metric(report):
    if report['annual_tokens'] is not None:
        return '年度使用 Token', report['annual_tokens'], '所选平台账号统计'
    if report['lifetime_tokens'] is not None:
        return '累计使用 Token 数', report['lifetime_tokens'], '账号累计读取于 ' + report.get('lifetime_as_of',report['as_of']) + ' · 年度日记录未齐'
    for p in report['platforms']:
        if p['annual_tokens'] is not None:
            return p['name'] + ' · 年度使用 Token', p['annual_tokens'], '其余平台账号累计暂不可用，未合计'
        if p['lifetime_tokens'] is not None:
            return p['name'] + ' · 累计使用 Token 数', p['lifetime_tokens'], '读取于 ' + report.get('lifetime_as_of',report['as_of']) + ' · 其余平台累计未合计'
    return '账号累计使用 Token 数', None, '未取得完整账号统计 · 不用本地记录替代'


def render_yearbook(report, path=None, theme=DEFAULT_THEME):
    from PIL import Image, ImageDraw
    if theme not in ALL_THEMES:
        raise ValueError('未知分享图主题')
    if theme in THEMES:
        from .yearbook_styles import render_style
        data=render_style(report,theme)
        if path is not None:
            with Path(path).open('xb') as target:target.write(data)
        return data
    paper = theme == 'paper'
    bg, fg = ('#F0ECDF', '#202F27') if paper else ('#17251F', '#F4F0E7') if theme == 'orbit' else ('#191B1A', '#F3F0E7')
    muted = '#62695E' if paper else '#B2BBAE'
    accent = '#8A3F24' if paper else '#D6EAB3' if theme == 'orbit' else '#EDAA7F'
    rule = '#C3C6B8' if paper else '#465247'
    im = Image.new('RGB', (1080,1440), bg)
    draw = ImageDraw.Draw(im)

    def text(x,y,value,size=28,color=fg,weight=400,width=952,right=False):
        value = ' '.join(str(value).split())
        size = int(size)
        while draw.textlength(value,font=font(size,weight)) > width and size > 20:
            size -= 1
        while draw.textlength(value,font=font(size,weight)) > width and value:
            value = value[:-2] + '…' if len(value)>2 else ''
        draw.text((x,y),value,fill=color,font=font(size,weight),anchor='rt' if right else 'lt')

    def wrap(x,y,value,size=36,width=880,color=fg,limit=2):
        chars = ' '.join(str(value).split())
        rows, row = [], ''
        for char in chars:
            if draw.textlength(row+char,font=font(size,550)) > width:
                rows.append(row); row=char
            else:
                row+=char
        if row: rows.append(row)
        if len(rows)>limit:
            rows=rows[:limit]; rows[-1]=rows[-1][:-1]+'…'
        for i,line in enumerate(rows):
            text(x,y+i*(size+10),line,size,color,550,width)

    def line(y):
        draw.line((64,y,1016,y),fill=rule,width=1)

    def platforms(y, x=64, detail=False):
        step=952/max(len(report['platforms']),1)
        for p in report['platforms']:
            logo = ASSETS/'brands'/f"{p['platform']}.png"
            if logo.is_file():
                with Image.open(logo) as original:
                    icon=original.convert('RGBA'); icon.thumbnail((34,34))
                    im.paste(icon,(round(x),y),icon)
            text(x+46,y+2,p['name'],23,fg,500,step-50)
            if detail:
                label = '账号累计已核验' if p['lifetime_tokens'] is not None else '已导入记录' if p['recorded_tokens'] is not None else ''
                text(x+46,y+40,label,20,muted,width=step-50)
            x += step

    def token_block(y, size=142):
        label, value, note = hero_metric(report)
        text(64,y,label,25,muted,500)
        number=compact(value,1) if value is not None else '暂不可用'
        text(58,y+47,number,size if value is not None else 82,accent,750,964)
        text(64,y+size+65,f'{value:,} tokens' if value is not None else note,25,muted,width=952)
        if value is not None:
            text(64,y+size+106,note,20,muted)

    def habits(y):
        text(64,y,'记录中使用天数',23,muted)
        text(64,y+42,str(report['activity']['recorded_active_days']),58,fg,650,300)
        text(220,y+63,'天',26,muted)
        draw.line((540,y,540,y+113),fill=rule,width=1)
        text(590,y,'记录中最长连续使用',23,muted)
        text(590,y+42,str(report['activity']['longest_recorded_streak']),58,fg,650,300)
        text(746,y+63,'天',26,muted)

    def keywords(y, big=False):
        words=report['keywords']
        if not words: return
        text(64,y,'年度创作关键词',22,muted)
        for i,row in enumerate(words):
            x=64+i*328
            text(x,y+44,row['keyword'],46 if big else 36,accent if big else fg,650,292)
            text(x,y+100 if big else y+91,f"{row['task_count']} 个任务",20,muted,width=285)

    def work(y, height=202):
        selected=report['representative']
        if not selected: return
        draw.rounded_rectangle((64,y,1016,y+height),radius=10,fill='#293A30' if paper else '#EAE7DD')
        light='#F0ECDF' if paper else '#252F27'
        secondary='#C7D2BD' if paper else '#5A655A'
        text(92,y+23,'我的年度代表作' if selected['status']=='selected' else '反复打磨的创作主题',23,secondary,500,850)
        wrap(92,y+65,selected['title'],33,890,light,2)
        if selected:
            text(92,y+height-46,f"记录用量 {selected['total_tokens']:,} tokens",27,secondary,550,890)

    def peak(y):
        p=report['peak_day']
        if not p:return
        text(64,y,'年度用量高光日',23,muted)
        text(64,y+40,p['date'].replace('-','.'),34,fg,500,500)
        if p: text(1016,y+42,f"{p['total_tokens']:,} tokens",30,accent,600,450,True)

    text(64,52,'token summary',28,fg,650)
    text(1016,55,f"{report['year']}  /  {'演示数据' if report.get('demo') else 'ANNUAL'}",23,muted,500,400,True)
    lifetime_label = f"历史累计 {report['lifetime_tokens']:,}" if report['lifetime_tokens'] is not None else ''
    if lifetime_label and report.get('lifetime_as_of',report['as_of'])!=report['as_of']:
        lifetime_label += f"（读取于 {report['lifetime_as_of']}）"
    elif lifetime_label:
        lifetime_label += ' tokens'
    line(104)
    if theme=='ink':
        platforms(126)
        text(64,198,'我的 AI 创作年鉴',56,fg,650)
        text(64,271,report['identity']['label'] if report.get('identity') else '每一次尝试，都留下了足迹。',28,accent)
        token_block(339,136)
        lifetime=report['lifetime_tokens']
        if lifetime is not None:
            text(1016,606,lifetime_label,22,muted,400,952,True)
        line(645); habits(673); line(800); peak(824)
        work(932,198); keywords(1163)
    elif theme=='paper':
        text(60,136,str(report['year']),100,accent,700)
        text(1016,153,'我的 AI',42,fg,550,450,True)
        text(1016,209,'创作年鉴',42,fg,550,450,True)
        platforms(277); line(337)
        keywords(365,True)
        work(530,205)
        token_block(773,106)
        if report['lifetime_tokens'] is not None:
            text(1016,1013,lifetime_label,22,muted,400,952,True)
        line(1051); habits(1075)
        p=report['peak_day']
        if p:text(64,1233,'年度高光日 '+p['date']+' · '+f"{p['total_tokens']:,} tokens",23,muted)
    else:
        text(64,149,'这一年，我的 AI 搭档',49,fg,650)
        text(64,218,report['identity']['label'] if report.get('identity') else '让好奇心，成为创作的起点。',28,accent)
        platforms(286,detail=True); line(381)
        token_block(417,118)
        if report['lifetime_tokens'] is not None:
            text(1016,665,lifetime_label,23,muted,400,952,True)
        line(714); habits(741)
        work(893,204); keywords(1130,True)
    line(1300)
    text(64,1324,'这一年的创作，值得留下。',28,fg,550,952)
    through=next((p.get('daily_through') for p in report['platforms'] if p.get('daily_through')),None)
    detail=f"账号日记录至 {through}" if through else '账号统计与已记录范围分列，详见报告'
    text(64,1370,f"截至 {report['as_of']} · {detail}",18,muted,width=952)
    text(64,1402,'活跃天数含自动任务 · 创作主题与关键词来自已记录任务',17,muted,width=952)
    output=BytesIO(); im.save(output,format='PNG',optimize=True)
    data=output.getvalue()
    if path is not None:
        with Path(path).open('xb') as target: target.write(data)
    return data
