"""Portable, data-driven renderers for the three approved annual posters.

The record, postage and echo contours are decorative; their geometry never
encodes usage, completion counts, human working time or user rankings.
"""
from functools import lru_cache
from io import BytesIO
from math import cos, pi, sin
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, PngImagePlugin


ASSETS = Path(__file__).resolve().parents[2] / 'assets'
SIZE = (1080, 1440)
SCALE = 2
NAMES = {'codex': 'Codex', 'workbuddy': 'WorkBuddy', 'trae': 'TRAE', 'cursor': 'Cursor'}


def _clean(value):
    return ' '.join(str(value or '').split())


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _compact(value):
    """Round using integer arithmetic, including integers beyond float range."""
    if value is None:
        return '暂不可用', ''
    if value < 10000:
        return str(value), ''
    if value >= 10**15:
        digits = str(value)
        return f'{digits[0]}.{digits[1]}×10^{len(digits)-1}', ''
    divisor, unit = (10**12, '万亿') if value >= 10**12 else (10**8, '亿') if value >= 10**8 else (10000, '万')
    tenth = (value * 10 + divisor // 2) // divisor
    return f'{tenth // 10}.{tenth % 10}', unit


def style_content(report):
    """Map a sanitized yearbook to display copy without changing its scope.

    In particular, an incomplete aggregate remains unavailable even when one
    account is known. Recorded usage can only appear in a separately named line.
    """
    platforms = [dict(platform=p['platform'], name=NAMES.get(p['platform'], _clean(p.get('name'))))
                 for p in report.get('platforms', []) if p.get('platform') in NAMES]
    value = _count(report.get('lifetime_tokens'))
    number, unit = _compact(value)
    secondary = ''
    if value is None:
        annual = _count(report.get('annual_tokens'))
        recorded = [_count(p.get('annual_recorded_tokens')) for p in report.get('platforms', [])]
        if annual is not None:
            secondary = f'本年账号用量 {annual:,} tokens'
        elif any(n is not None for n in recorded):
            secondary = f'本年已记录 {sum(n for n in recorded if n is not None):,} tokens（部分范围）'
    work = report.get('representative')
    if work and _clean(work.get('title')):
        selected = work.get('status') == 'selected'
        title = work['title'] if selected else next(iter(work.get('topics') or []), work['title'])
        work = dict(label='我的年度代表作' if selected else '反复打磨的主题',
                    title=_clean(title), days=_count(work.get('active_days')))
    else:
        work = None
    cutoff = '截至 ' + _clean(report.get('as_of')).replace('-', '.')
    lifetime_as_of = _clean(report.get('lifetime_as_of') or report.get('as_of'))
    if value is not None and lifetime_as_of != report.get('as_of'):
        cutoff += ' · 账号累计读取于 ' + lifetime_as_of.replace('-', '.')
    names = ' / '.join(p['name'] for p in platforms)
    records = '本机记录' if len(platforms) == 1 and platforms[0]['platform'] == 'codex' else '已记录用量'
    source = ((names + ' 账号统计') if value is not None and names else '账号累计暂不可用')
    source += f' · 活跃日来自{records}（含自动任务）'
    return dict(year=str(report.get('year', '')), platforms=platforms,
                metric_value=value, label='累计使用 Token' if value is not None else '账号累计使用 Token',
                number=number, unit=unit, exact=f'{value:,} tokens' if value is not None else '',
                secondary=secondary, active_days=_count((report.get('activity') or {}).get('recorded_active_days')),
                keywords=[dict(keyword=_clean(k.get('keyword')), task_count=_count(k.get('task_count')))
                          for k in (report.get('keywords') or []) if _clean(k.get('keyword'))][:3],
                work=work, cutoff=cutoff, source=source, demo=bool(report.get('demo')),
                as_of=_clean(report.get('as_of')).replace('-', '.'))


@lru_cache(maxsize=256)
def _font(size, weight=400, serif=False):
    filename = 'LibreBaskerville[wght].ttf' if serif else 'NotoSansSC.ttf'
    face = ImageFont.truetype(str(ASSETS / 'fonts' / filename), max(1, round(size * SCALE)))
    face.set_variation_by_axes([min(700, max(400, weight)) if serif else weight])
    return face


class _Canvas:
    def __init__(self, size=SIZE, background=None):
        self.image = Image.new('RGBA', tuple(round(v * SCALE) for v in size), background or (0, 0, 0, 0))
        self.draw = ImageDraw.Draw(self.image)

    @staticmethod
    def box(box):
        return tuple(round(v * SCALE) for v in box)

    def ellipse(self, box, fill=None, outline=None, width=1):
        self.draw.ellipse(self.box(box), fill=fill, outline=outline, width=round(width * SCALE))

    def rect(self, box, fill=None, outline=None, width=1, radius=0):
        if radius:
            self.draw.rounded_rectangle(self.box(box), radius=round(radius * SCALE), fill=fill,
                                        outline=outline, width=round(width * SCALE))
        else:
            self.draw.rectangle(self.box(box), fill=fill, outline=outline, width=round(width * SCALE))

    def line(self, points, fill, width=1):
        self.draw.line([tuple(round(v * SCALE) for v in p) for p in points], fill=fill,
                       width=max(1, round(width * SCALE)), joint='curve')

    def width(self, text, size, weight=400, serif=False, tracking=0):
        return self.draw.textlength(text, font=_font(size, weight, serif)) / SCALE + max(0, len(text)-1) * tracking

    def text(self, x, y, text, size, color, weight=400, width=None, align='left',
             serif=False, tracking=0, minimum=16):
        text = _clean(text)
        width = width if width is not None else self.image.width / SCALE - x
        while size > minimum and self.width(text, size, weight, serif, tracking) > width:
            size -= 1
        if self.width(text, size, weight, serif, tracking) > width:
            while text and self.width(text + '…', size, weight, serif, tracking) > width:
                text = text[:-1]
            text += '…'
        measured = self.width(text, size, weight, serif, tracking)
        if align == 'center':
            x += (width - measured) / 2
        elif align == 'right':
            x += width - measured
        if tracking:
            face = _font(size, weight, serif)
            baseline = round(y * SCALE) - face.getbbox(text, anchor='ls')[1]
            for char in text:
                self.draw.text((round(x * SCALE), baseline), char,
                               font=face, fill=color, anchor='ls')
                x += self.width(char, size, weight, serif) + tracking
        else:
            self.draw.text((round(x * SCALE), round(y * SCALE)), text,
                           font=_font(size, weight, serif), fill=color, anchor='lt')
        return measured

    def paragraph(self, x, y, text, size, color, width, height, weight=400,
                  serif=False, align='left', exact=False, minimum=18):
        """Fit exact values without ellipsis; public work titles may be shortened."""
        text = _clean(text)

        def rows_at(point_size):
            rows, remaining = [], text
            while remaining:
                end = 1
                while end < len(remaining) and self.width(remaining[:end+1], point_size, weight, serif) <= width:
                    end += 1
                if exact and end < len(remaining):
                    breaks = [i+1 for i, char in enumerate(remaining[:end]) if char in ', ']
                    if breaks and breaks[-1] >= end/2:
                        end = breaks[-1]
                rows.append(remaining[:end])
                remaining = remaining[end:]
            return rows

        rows = rows_at(size)
        floor = 1 if exact else minimum
        while size > floor and len(rows) * size * 1.35 > height:
            size -= 1
            rows = rows_at(size)
        allowed = max(1, int(height / (size * 1.35)))
        if not exact and len(rows) > allowed:
            rows = rows[:allowed]
            rows[-1] = rows[-1][:-1] + '…'
        for i, row in enumerate(rows):
            # Preserve every exact-value character, including a wrapped space.
            if exact:
                measured = self.width(row, size, weight, serif)
                left = x + ((width-measured)/2 if align == 'center' else width-measured if align == 'right' else 0)
                self.draw.text((round(left*SCALE), round((y+i*size*1.35)*SCALE)), row,
                               font=_font(size, weight, serif), fill=color, anchor='lt')
            else:
                self.text(x, y+i*size*1.35, row, size, color, weight, width, align, serif, minimum=size)
        return len(rows)*size*1.35

    def paste(self, other, x, y, angle=0):
        layer = other.image if isinstance(other, _Canvas) else other
        if angle:
            rotated = layer.rotate(angle, Image.Resampling.BICUBIC, expand=True)
            x -= (rotated.width-layer.width)/(2*SCALE)
            y -= (rotated.height-layer.height)/(2*SCALE)
            layer = rotated
        self.image.alpha_composite(layer, (round(x*SCALE), round(y*SCALE)))


def _logo(canvas, platform, x, y, size, dark=False):
    path = ASSETS / 'brands' / f'{platform}.png'
    if not path.is_file():
        return
    with Image.open(path) as original:
        image = original.convert('RGBA')
        image.thumbnail((round(size*SCALE), round(size*SCALE)), Image.Resampling.LANCZOS)
    if dark and platform == 'codex':
        alpha = image.getchannel('A')
        image = ImageOps.invert(image.convert('RGB')).convert('RGBA')
        image.putalpha(alpha)
    mask = Image.new('L', image.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, image.width, image.height), radius=size*SCALE/4, fill=255)
    image.putalpha(ImageChops.multiply(image.getchannel('A'), mask))
    canvas.paste(image, x, y)


def _platforms(canvas, content, y, color, left=355, right=1020):
    platforms = content['platforms']
    size, icon = (26, 42) if len(platforms) == 1 else (21, 29)
    widths = [canvas.width(p['name'], size, 600) + icon + 12 for p in platforms]
    x = max(left, right - sum(widths) - max(0, len(widths)-1)*20)
    for p, width in zip(platforms, widths):
        _logo(canvas, p['platform'], x, y, icon)
        canvas.text(x+icon+12, y+max(0, (icon-size)/2), p['name'], size, color, 600, width-icon-12)
        x += width+20


def _value(canvas, content, x, y, width, size, unit_size, color, weight=700, serif=False,
           align='left', tracking=0):
    if content['metric_value'] is None:
        canvas.text(x, y+18, content['number'], min(size, 78), color, 600, width, align)
        return
    number, unit = content['number'], content['unit']
    number, _, exponent = number.partition('^')
    unit_width = canvas.width(unit, unit_size, weight) if unit else 0
    gap = 13 if unit else 0
    def extra_width(point_size):
        return canvas.width(exponent, max(18, round(point_size*.42)), weight, serif)+8 if exponent else 0
    while size > 28 and canvas.width(number, size, weight, serif, tracking) + unit_width + gap + extra_width(size) > width:
        size -= 1
    number_width = canvas.width(number, size, weight, serif, tracking)
    total_width = number_width + unit_width + gap + extra_width(size)
    if align == 'center':
        x += (width-total_width)/2
    canvas.text(x, y, number, size, color, weight, number_width+1, serif=serif,
                tracking=tracking, minimum=size)
    if exponent:
        exponent_size = max(18, round(size*.42))
        canvas.text(x+number_width+8, y+2, exponent, exponent_size, color, weight,
                    extra_width(size), serif=serif, minimum=exponent_size)
    if unit:
        # Align Chinese units with the numeral's visible baseline.
        number_height = _font(size, weight, serif).getbbox(number, anchor='lt')[3]/SCALE
        unit_height = _font(unit_size, weight).getbbox(unit, anchor='lt')[3]/SCALE
        canvas.text(x+number_width+gap, y+number_height-unit_height, unit, unit_size, color,
                    min(weight, 700) if serif else weight, unit_width+1, minimum=unit_size)


def _exact(canvas, content, x, y, width, height, color, size=25, align='left', serif=False):
    value = content['exact'] or content['secondary']
    if value:
        if not content['exact'] and '（' in value and canvas.width(value, size) > width:
            value, scope = value.split('（', 1)
            used = canvas.paragraph(x, y, value, size, color, width, height-size*1.5,
                                    align=align, exact=True)
            canvas.text(x, y+used+5, '（'+scope, size-2, color, width=width, align=align)
            return
        canvas.paragraph(x, y, value, size, color, width, height, weight=400,
                         serif=serif and bool(content['exact']), align=align, exact=True)


def _keyword_line(canvas, content, x, y, width, size, color, dot_color, gap, align='left'):
    words = [row['keyword'] for row in content['keywords']]
    while size > 20:
        total = sum(canvas.width(word, size, 500) for word in words) + (len(words)-1)*(gap*2+5)
        if total <= width:
            break
        size -= 1
    if total > width:
        canvas.text(x, y, ' · '.join(words), size, color, 500, width, align)
        return
    if align == 'right':
        x += width-total
    for i, word in enumerate(words):
        x += canvas.text(x, y, word, size, color, 500, width)
        if i < len(words)-1:
            x += gap
            canvas.ellipse((x, y+size*.4, x+5, y+size*.4+5), dot_color)
            x += gap+5


def _work(canvas, content, theme):
    work = content['work']
    if not work:
        return
    title, days = work['title'], work['days']
    if theme == 'rhythm':
        ink = '#3d2428'
        canvas.text(61, 1173, work['label'], 26, ink, 500, 940)
        title_width = 620 if days is not None else 958
        long = canvas.width(title, 64, 850) > title_width
        canvas.rect((58, 1275, 316, 1293), fill='#d6ed72', radius=9)
        canvas.paragraph(61, 1216 if not long else 1210, title, 64 if not long else 37, ink,
                         title_width, 81, weight=850, minimum=27)
        if days is not None:
            digits = str(days)
            nwidth = min(110, canvas.width(digits, 69, 850))
            canvas.text(737, 1221, digits, 69, ink, 850, nwidth)
            canvas.text(737+nwidth+14, 1252, '个有记录的日子', 27, ink, 500, 280-nwidth)
    elif theme == 'collection':
        canvas.line([(74, 1162), (1006, 1162)], '#9ca7aa')
        canvas.text(74, 1197, work['label'], 23, '#75624e', 400, 932)
        width = 650 if days is not None else 932
        long = canvas.width(title, 54, 500) > width
        canvas.paragraph(74, 1247 if not long else 1239, title, 54 if not long else 34, '#183c64',
                         width, 80, weight=500, minimum=25)
        if days is not None:
            canvas.text(744, 1256, str(days), 41, '#a9402e', 400, 74, serif=True, align='right')
            canvas.text(827, 1260, '个有记录的日子', 26, '#183c64', width=180)
    else:
        canvas.line([(68, 1036), (68, 1154)], '#e4ec95', 3)
        canvas.text(95, 1045, work['label'], 24, '#f0c6b4', width=900)
        width = 610 if days is not None else 920
        long = canvas.width(title, 49, 650) > width
        canvas.paragraph(95, 1100 if not long else 1090, title, 49 if not long else 32, '#fff1dc',
                         width, 75, weight=650, minimum=24)
        if days is not None:
            start = min(730, 95+canvas.width(title, 49, 650)+23) if not long else 730
            canvas.text(start, 1118, f'{days} 个有记录的日子', 28, '#fff1dc', width=1016-start)


def _rhythm(content):
    canvas = _Canvas(background='#fff4d9')
    ink = '#3d2428'
    brand_width = canvas.text(60, 55, 'token summary', 26, ink, 800, 260, tracking=-.8)
    canvas.ellipse((72+brand_width, 59, 84+brand_width, 71), '#ee5743')
    _platforms(canvas, content, 43, ink)
    canvas.text(61, 135, content['year']+' 我的 AI 创作年度总结', 29, ink, 500, 950)
    if content['demo']:
        canvas.text(828, 137, '演示数据', 23, '#b63d31', 600, 192, 'right')
    stroke = _Canvas((230, 65))
    stroke.rect((0, 8, 216, 56), fill='#b5ce50', radius=24)
    stroke.rect((0, 0, 216, 48), fill='#d6ed72', radius=24)
    canvas.paste(stroke, 722, 201, 23)
    canvas.text(53, 193, '这一年，', 101, ink, 900, 760, tracking=-5.5)
    title_width = canvas.text(53, 310, '灵感有回响', 101, ink, 900, 760, tracking=-5.5)
    title_face = _font(101, 900)
    period_y = 310+(title_face.getbbox('。', anchor='ls')[1]-title_face.getbbox('灵感有回响', anchor='ls')[1])/SCALE
    canvas.text(53+title_width-3, period_y, '。', 101, '#ee5743', 900, 110)
    canvas.ellipse((334, 405, 1094, 1165), '#c63e34')
    canvas.ellipse((324, 391, 1084, 1151), '#ec5b47')
    for inset in (27, 53, 81, 108):
        canvas.ellipse((324+inset, 391+inset, 1084-inset, 1151-inset), outline='#c64d3f', width=2)
    canvas.ellipse((458, 525, 950, 1017), '#fac3ce', '#fbcbd3', 2)
    canvas.ellipse((669, 570, 685, 586), ink)
    canvas.text(463, 635, content['label'], 29, ink, 650, 480, 'center')
    _value(canvas, content, 479, 707, 450, 139, 57, ink, 900, align='center', tracking=-8)
    _exact(canvas, content, 490, 850, 428, 112, ink, align='center')
    if content['active_days'] is not None:
        badge = _Canvas((310, 320))
        badge.ellipse((8, 18, 300, 310), '#aec84c')
        badge.ellipse((8, 8, 300, 300), '#d6ed72')
        badge.text(26, 70, str(content['active_days']), 142, ink, 900, 256, 'center', tracking=-7)
        badge.text(27, 222, '个有记录的日子', 26, ink, 650, 255, 'center')
        canvas.paste(badge, 55, 432, 9)
    if content['keywords']:
        canvas.text(61, 812, '今年的关键词', 25, ink, 500, 322)
        for i, word in enumerate(content['keywords']):
            y = 872+i*70
            width = canvas.text(61, y, word['keyword'], 39, ink, 850, 175)
            if word['task_count'] is not None:
                canvas.text(61+width+16, y+14, f"{word['task_count']} 个任务", 23, ink, 500, 319-width-16)
    _work(canvas, content, 'rhythm')
    canvas.text(61, 1337, content['cutoff'], 23, ink, 500, 958)
    canvas.text(61, 1378, content['source'], 22, '#685052', 500, 958)
    return canvas


def _collection(content):
    canvas = _Canvas(background='#f1e8d7')
    ink, red, cream = '#183c64', '#a9402e', '#fbf1db'
    canvas.rect((24, 24, 1055, 1415), outline='#c9c7bf')
    canvas.text(72, 68, 'token summary', 28, ink, serif=True, width=330)
    _platforms(canvas, content, 61, ink, right=1008)
    if content['demo']:
        canvas.text(570, 160, '演示数据', 21, red, 500, 180)
    year_width = canvas.text(74, 156, content['year'], 31, ink, serif=True, width=110)
    canvas.text(74+year_width+15, 157, '我的 AI 创作年度总结', 25, ink, 500, 600)
    canvas.text(71, 218, '这一年，', 76, ink, 560, 700, tracking=-1.3)
    canvas.text(71, 322, '把想法慢慢收藏。', 76, ink, 410, 900, tracking=-1.3)
    canvas.line([(747, 211), (1028, 276)], '#cc9581', 2)
    canvas.line([(741, 236), (1022, 301)], '#cc9581', 2)
    canvas.ellipse((786, 155, 980, 349), outline=red, width=3)
    canvas.ellipse((797, 166, 969, 338), outline=red, width=1)
    canvas.rect((816, 205, 951, 296), fill='#f1e8d7')
    canvas.text(817, 215, '截至', 22, red, width=134, align='center')
    canvas.line([(870, 249), (897, 249)], red)
    canvas.text(809, 271, content['as_of'], 24, red, width=150, align='center', serif=True)
    stamp = _Canvas((944, 429), ink)
    stamp.rect((32, 32, 912, 397), outline='#c1c5bc')
    stamp.rect((39, 39, 905, 390), outline='#768c98')
    stamp.text(69, 68, content['label'], 29, cream, 450, 650)
    stamp.text(758, 69, content['year'], 30, cream, width=120, align='right', serif=True)
    _value(stamp, content, 61, 151, 800, 178, 67, cream, 400, serif=True, tracking=-7)
    if content['exact'] and stamp.width(content['exact'], 27, serif=True) > 730:
        _exact(stamp, content, 73, 325, 730, 58, cream, size=24, serif=True)
    else:
        _exact(stamp, content, 73, 345, 730, 50, cream, size=27, serif=True)
    star = [(853, 328), (859, 342), (874, 349), (859, 356), (853, 371), (846, 356), (832, 349), (846, 342)]
    stamp.draw.polygon([stamp.box(p) for p in star], fill=cream)
    for x in range(22, 945, 28):
        for y in (0, 429):
            stamp.ellipse((x-8, y-8, x+8, y+8), '#f1e8d7')
    for y in range(22, 430, 28):
        for x in (0, 944):
            stamp.ellipse((x-8, y-8, x+8, y+8), '#f1e8d7')
    shadow = _Canvas((944, 429), (77, 50, 28, 15))
    canvas.paste(shadow, 68, 461, 2.6)
    canvas.paste(stamp, 68, 452, 2.6)
    if content['active_days'] is not None:
        width = canvas.text(74, 947, str(content['active_days']), 88, red, width=190, serif=True)
        canvas.text(74+width+20, 985, '个有使用记录的日子', 31, ink, width=720)
    if content['keywords']:
        canvas.text(76, 1057, '年度', 23, '#75624e', width=160)
        canvas.text(76, 1092, '关键词', 23, '#75624e', width=160)
        _keyword_line(canvas, content, 290, 1070, 716, 38, ink, red, 39, 'right')
    _work(canvas, content, 'collection')
    if '累计读取于' in content['cutoff']:
        canvas.text(72, 1330, content['cutoff'], 20, '#6e6559', width=936)
    canvas.text(72, 1366, content['source'], 22, '#6e6559', width=936)
    return canvas


@lru_cache(maxsize=1)
def _echo_art():
    art = _Canvas()
    for i in range(37):
        t = i/36
        width, height = 224+656*t, 310+570*t
        left, top, angle = 448-302*t, 483-283*t, (29-12*t)*pi/180
        points = []
        # CSS's elliptical 48% upper corners and 6% lower corners.
        for cx, cy, rx, ry, begin in ((.48*width, .48*height, .48*width, .48*height, pi),
                                    (.52*width, .48*height, .48*width, .48*height, 1.5*pi),
                                    (.94*width, .94*height, .06*width, .06*height, 0),
                                    (.06*width, .94*height, .06*width, .06*height, .5*pi)):
            for step in range(41):
                theta = begin+step*pi/80
                x, y = cx+rx*cos(theta)-width/2, cy+ry*sin(theta)-height/2
                points.append((left+width/2+x*cos(angle)-y*sin(angle),
                               top+height/2+x*sin(angle)+y*cos(angle)))
        points.append(points[0])
        color = (248, 164, 141) if (i+1)%4 == 0 else (255, 183, 149)
        art.line(points, color+(round((.95-.64*t)*255),), 2)
    horizontal = Image.new('L', (SIZE[0]*SCALE, 1))
    horizontal.putdata([round(255*(.2+.48*(x/(1080*SCALE))/.4)) if x < 432*SCALE else
                        round(255*(.68+.32*((x/(1080*SCALE))-.4)/.22)) if x < 670*SCALE else 255
                        for x in range(SIZE[0]*SCALE)])
    horizontal = horizontal.resize(art.image.size)
    vertical = Image.new('L', (1, SIZE[1]*SCALE))
    vertical.putdata([round(255*y/(360*SCALE)) if y < 360*SCALE else 255 if y < 950*SCALE else
                      max(0, round(255*(1109*SCALE-y)/(159*SCALE))) for y in range(SIZE[1]*SCALE)])
    vertical = vertical.resize(art.image.size)
    art.image.putalpha(ImageChops.multiply(art.image.getchannel('A'), ImageChops.multiply(horizontal, vertical)))
    return art.image


def _echo(content):
    canvas = _Canvas(background='#321827')
    cream, peach = '#fff1dc', '#f2c8b5'
    canvas.paste(_echo_art(), 0, 0)
    # A deterministic paper grain, unrelated to any count in the report.
    grain = _Canvas()
    for y in range(3, 1440, 7):
        for x in range(3, 1080, 6):
            grain.ellipse((x, y, x+.65, y+.65), (255, 217, 190, 6))
    canvas.paste(grain, 0, 0)
    platforms = content['platforms']
    for i, platform in enumerate(platforms):
        _logo(canvas, platform['platform'], 64+i*44, 53, 37, dark=True)
    brand_x = 64+len(platforms)*44+7 if platforms else 64
    canvas.text(brand_x, 62, 'token summary', 26, cream, 500, 500)
    canvas.text(915, 61, content['year'], 28, cream, 500, 100, 'right', tracking=3)
    if content['demo']:
        canvas.text(766, 65, '演示数据', 21, peach, 500, 130)
    canvas.text(64, 168, '我的 AI 创作年度总结', 27, '#f0c6b4', 450, 950)
    canvas.text(64, 234, '想法的回声', 108, cream, 760, 950, tracking=-5)
    canvas.text(69, 366, '这一年，', 30, peach, width=800)
    canvas.text(69, 415, '让好奇心有了形状。', 30, peach, width=800)
    spark = _Canvas((48, 48))
    spark.ellipse((21, 0, 26, 47), '#e4ec95')
    spark.ellipse((0, 21, 47, 26), '#e4ec95')
    canvas.paste(spark, 871, 359, -12)
    canvas.text(64, 598, content['label'], 30, cream, width=950)
    _value(canvas, content, 64, 665, 910, 166, 66, cream, 650, tracking=-9)
    _exact(canvas, content, 64, 835, 910, 74, peach, size=26)
    if content['active_days'] is not None:
        canvas.line([(69, 928), (99, 928)], '#e4ec95', 2)
        width = canvas.text(119, 904, str(content['active_days']), 70, cream, 600, 250)
        canvas.text(119+width+17, 933, '个有使用记录的日子', 31, cream, width=680)
    _work(canvas, content, 'echo')
    if content['keywords']:
        canvas.text(68, 1220, '年度创作关键词', 24, '#f0c6b4', width=195)
        _keyword_line(canvas, content, 272, 1214, 744, 32, cream, '#e4ec95', 30)
    canvas.line([(65, 1300), (1016, 1300)], '#72535c')
    names = ' · '.join(p['name'] for p in platforms)
    historical = '累计读取于' in content['cutoff']
    canvas.text(65, 1334, names, 23, '#f4d7c7', width=600 if not historical else 410)
    canvas.text(650 if not historical else 480, 1334, content['cutoff'], 23 if not historical else 18,
                '#f4d7c7', width=366 if not historical else 536, align='right')
    canvas.text(65, 1381, content['source'], 22, '#e8c4b4', width=951)
    return canvas


def render_style(report, theme):
    """Render rhythm, collection or echo to an exact 1080 × 1440 PNG."""
    renderers = {'rhythm': _rhythm, 'collection': _collection, 'echo': _echo}
    if theme not in renderers:
        raise ValueError('未知分享图主题')
    content = style_content(report)
    canvas = renderers[theme](content)
    image = canvas.image.convert('RGB').resize(SIZE, Image.Resampling.LANCZOS)
    description = [content['year']+' 我的 AI 创作年度总结', '演示数据' if content['demo'] else '',
                   content['label']+' '+content['number']+content['unit'], content['exact'],
                   content['secondary'], content['cutoff'], content['source']]
    if content['work']:
        description.append(content['work']['label']+'：'+content['work']['title'])
    metadata = PngImagePlugin.PngInfo()
    metadata.add_itxt('Description', '\n'.join(line for line in description if line))
    output = BytesIO()
    image.save(output, format='PNG', optimize=True, pnginfo=metadata)
    return output.getvalue()
