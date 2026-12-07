"""Self-contained private share preview, no network or task-text execution."""
import base64
from copy import deepcopy
import html
import json

from .yearbook_image import render_yearbook, THEMES, LEGACY_THEMES, DEFAULT_THEME
from .share_image import duration_label


def render_html(report, theme=DEFAULT_THEME, initial_images=None):
    esc=lambda v:html.escape(str(v),quote=True)
    number=lambda n:f'{n:,}' if n is not None else '暂不可用'
    candidates=report['candidates'][:4]
    selected=report.get('representative')
    if selected and selected['key'] not in {t['key'] for t in candidates}:
        candidates=([selected]+candidates)[:4]
    variants={}
    available=dict(THEMES)
    if theme in LEGACY_THEMES:available[theme]=LEGACY_THEMES[theme]
    if theme not in available:raise ValueError('未知分享图主题')
    for style in available:
        choices=[]
        for choice in [None]+candidates:
            preview=deepcopy(report)
            if choice:
                preview['representative']=dict(choice,status='selected')
            image=(initial_images or {}).get(style) if choice is None else None
            choices.append('data:image/png;base64,'+base64.b64encode(image or render_yearbook(preview,theme=style)).decode('ascii'))
        variants[style]=choices
    payload=json.dumps(dict(images=variants,theme=theme),ensure_ascii=False).replace('<','\\u003c').replace('&','\\u0026')
    options='<option value="0">保留当前推荐</option>'+''.join(
        f'<option value="{i+1}">{esc(t["title"])} · {t["total_tokens"]:,} tokens</option>'
        for i,t in enumerate(candidates))
    styles=''.join(f'<option value="{esc(k)}"{" selected" if k==theme else ""}>{esc(v)}</option>' for k,v in available.items())
    thumbnails=''.join(f'<button type="button" data-theme="{k}" aria-pressed="{str(k==theme).lower()}" '
                      f'aria-label="选择{esc(v)}"><img src="{variants[k][0]}" alt="{esc(v)}预览"><span>{esc(v.split(" · ")[0])}</span></button>'
                      for k,v in THEMES.items())
    rows=''.join(f'<tr><th>{esc(p["name"])}</th><td>{number(p["lifetime_tokens"])}</td>'
                f'<td>{number(p["annual_tokens"])}</td><td>{number(p["recorded_tokens"])}</td>'
                f'<td>{number(p["annual_recorded_tokens"])}</td>'
                f'<td>{esc(p.get("record_start") or "未知")} — {esc(p.get("record_end") or "未知")}</td></tr>' for p in report['platforms'])
    tasks=''.join(f'<tr><td>{esc(t["title"])}</td><td>{esc(t["platform"])}</td><td>{t["total_tokens"]:,}</td>'
                 f'<td>{t["active_days"]}</td></tr>' for t in report['candidates'])
    warnings=''.join(f'<li>{esc(w)}</li>' for w in report['warnings'])
    runtime=duration_label(report['runtime']['total_ms'])
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{report['year']} · 我的 AI 创作年鉴</title>
<style>*{{box-sizing:border-box}}body{{margin:0;background:#eeeade;color:#23322a;font:16px/1.6 -apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif}}main{{max-width:1180px;margin:auto;padding:40px 24px}}header{{border-bottom:1px solid #b9c2b1;padding-bottom:20px;margin-bottom:30px}}h1{{font-size:36px;letter-spacing:-1px;margin:4px 0}}p{{color:#526050}}.grid{{display:grid;grid-template-columns:minmax(280px,1fr) minmax(290px,1fr);gap:40px}}img{{display:block;width:100%;height:auto;box-shadow:0 14px 50px #17251f22}}label{{display:block;font-weight:600;margin-top:24px}}select{{width:100%;padding:12px;border:1px solid #899982;background:#fffef8;border-radius:5px;font-size:16px;color:#23322a}}.button{{display:inline-block;margin-top:26px;background:#253e2e;color:white;padding:12px 25px;text-decoration:none;border-radius:6px}}small{{display:block;color:#56634f;margin-top:12px}}.style-strip{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-top:16px}}.style-strip button{{padding:5px;border:2px solid transparent;background:transparent;border-radius:5px;color:inherit;font:inherit;cursor:pointer}}.style-strip button[aria-pressed="true"]{{border-color:#426346;background:#e0e7d6}}.style-strip button:focus-visible{{outline:3px solid #426346;outline-offset:2px}}.style-strip img{{box-shadow:none}}.style-strip span{{display:block;font-size:14px;margin:6px 0 1px}}.tables{{overflow:auto;margin:36px 0}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;white-space:nowrap}}th,td{{text-align:left;padding:12px 14px;border-bottom:1px solid #c5cbbd}}th{{background:#dce3d3}}details{{margin:28px 0}}summary{{cursor:pointer;font-weight:600}}li{{margin:8px 0}}.note{{border-top:1px solid #b9c2b1;padding-top:20px}}@media(max-width:760px){{.grid{{grid-template-columns:1fr}}main{{padding:24px 16px}}h1{{font-size:28px}}}}</style>
<main><header><span>token summary / {report['year']}</span><h1>我的 AI 创作年鉴</h1><p>截至 {esc(report['as_of'])} · 选择你愿意分享的那一面。</p></header>
<div class="grid"><img id="preview" alt="年度总结分享图" src="{variants[theme][0]}"><section>
<h2>把这一年的创作留下来</h2><p>数字保持真实，样式由你选择。图片保存在本机，不会自动发布。</p>
<label for="theme">分享图样式</label><select id="theme">{styles}</select>
<div class="style-strip" aria-label="三种分享图风格">{thumbnails}</div>
<label for="work">选择年度代表作</label><select id="work">{options}</select>
<small>推荐依据为已记录的活跃日期和用量。选择代表作后，图片会标记为「我的年度代表作」；不代表系统已验证作品完成。</small>
<a class="button" id="download" download="token-summary-{report['year']}.png" href="{variants[theme][0]}">保存分享图片</a>
<small>当前{'默认隐藏原始任务标题，仅显示工作主题。' if report['private'] else '已开启原始任务标题，请在分享前检查。'}选择只影响这份本地预览。</small>
<p class="note">记录中使用 <b>{report['activity']['recorded_active_days']}</b> 天，最长连续 <b>{report['activity']['longest_recorded_streak']}</b> 天，包含自动任务。Codex 可核实运行时长：{runtime}，含等待，不等于人工工时。</p>
<p>关键词来自 {report['keyword_tasks_analyzed']} 个年度主任务标题的主题匹配，不是完整对话画像。平台间的聊天可能属于同一作品，不能把聊天数当完成作品数。</p>
</section></div>
<h2>数字来自哪里</h2><p>账号累计、年度账号统计与已记录用量分别列示。未知不等于零；已记录用量没有被当成完整账号累计。</p>
<div class="tables"><table><thead><tr><th>平台</th><th>账号累计 Token</th><th>年度账号 Token</th><th>已记录 Token（全部）</th><th>本年已记录 Token</th><th>全部记录日期范围</th></tr></thead><tbody>{rows}</tbody></table></div>
<p>账号累计读取日期：{esc(report.get('lifetime_as_of',report['as_of']))}，历史年度报告的年度值与当前账号累计分别列示。Codex 账号日统计使用服务端日期；其他有时区的明细按 {esc(report['timezone'])} 归日。覆盖范围只表示记录首末日期，不证明中间无缺失；无法按发生时间拆分的整会话快照不计入年度用量。</p>
<details><summary>查看年度任务记录 · {len(report['candidates'])} 项</summary><div class="tables"><table><thead><tr><th>任务</th><th>平台</th><th>本年记录 Token</th><th>有记录的天数</th></tr></thead><tbody>{tasks}</tbody></table></div></details>
<details><summary>数据覆盖说明</summary><ul>{warnings or '<li>账号用量核对通过；任务与时长仍以现有记录为限。</li>'}</ul></details>
<footer class="note">token summary · 本报告保存在本机。</footer></main>
<script type="application/json" id="data">{payload}</script><script>
const data=JSON.parse(document.getElementById('data').textContent);
const theme=document.getElementById('theme'),work=document.getElementById('work');
function update(){{const src=data.images[theme.value][Number(work.value)];document.getElementById('preview').src=src;document.getElementById('download').href=src;document.getElementById('download').download='token-summary-{report['year']}-'+theme.value+'.png';document.querySelectorAll('[data-theme]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.theme===theme.value)));}}
document.querySelectorAll('[data-theme]').forEach(button=>button.addEventListener('click',()=>{{theme.value=button.dataset.theme;update()}}));
theme.addEventListener('change',update);work.addEventListener('change',update);update();
</script></html>'''
