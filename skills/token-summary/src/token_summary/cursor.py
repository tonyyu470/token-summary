"""Read known Cursor Dashboard CSV exports, without credentials or private APIs.

CSV has no stable request ID. Preserve row multiplicity within an export and
accept only identical or non-overlapping snapshots; never invent request IDs
from timestamp/model alone. Account lifetime is not proven by an export.
"""
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re

MAX = 2**63-1
FIELDS = ('Date','Model','Input (w/o Cache Write)','Cache Read','Output Tokens','Total Tokens')


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def count(value):
    if not isinstance(value,str) or not re.fullmatch(r'[0-9]+',value.strip()):
        raise ValueError('Cursor CSV 包含无效 Token 计数，未导入任何行。')
    value=int(value)
    if value>MAX: raise ValueError('Cursor Token 计数超出范围。')
    return value


def timestamp(value):
    try:
        at=datetime.fromisoformat(value.strip().replace('Z','+00:00'))
        if at.tzinfo is not None:
            return at.astimezone(timezone.utc).isoformat()
    except (ValueError,TypeError,AttributeError,OverflowError):
        pass
    return None


def overlaps(a,b):
    return a['undated'] or b['undated'] or not (a['end']<b['start'] or b['end']<a['start'])


def _snapshot(path):
    before=path.stat()
    if before.st_size>64*1024*1024: raise ValueError('Cursor CSV 超过单文件 64 MiB 限制。')
    try:
        content=path.read_text(encoding='utf-8-sig')
        reader=csv.DictReader(io.StringIO(content),strict=True)
        header=reader.fieldnames or []
        if len(header)!=len(set(header)) or not set(FIELDS)<=set(header):
            raise ValueError('Cursor CSV 表头不受支持；请使用官方 Usage 页面导出的原文件。')
        normalized=[];actors=set()
        for raw in reader:
            if None in raw or any(v is None for v in raw.values()):
                raise ValueError('Cursor CSV 存在截断或多余列，整份导出未导入。')
            parts=[count(raw.get('Input (w/ Cache Write)','0')),count(raw['Input (w/o Cache Write)']),
                   count(raw['Cache Read']),count(raw['Output Tokens'])]
            total=count(raw['Total Tokens'])
            if sum(parts)!=total: raise ValueError('Cursor 总量与输入、缓存及输出拆分不符，整份导出未导入。')
            actor=raw.get('User','').strip().casefold()
            actors.add(actor)
            at=timestamp(raw['Date'])
            # Cost is not identity. Changes in pricing cannot create new tokens.
            normalized.append(dict(at=at,raw_date=raw['Date'].strip() if at is None else None,
                principal=digest(actor) if actor else 'unknown',
                model=raw['Model'].strip()[:200] or 'cursor-unknown',
                kind=raw.get('Kind','').strip(),max_mode=raw.get('Max Mode','').strip(),
                cloud=digest(raw.get('Cloud Agent ID','').strip()),
                automation=digest(raw.get('Automation ID','').strip()),
                input_tokens=sum(parts[:3]),output_tokens=parts[3],total_tokens=total,
                components=parts))
    except (UnicodeError,csv.Error) as exc:
        raise ValueError('Cursor CSV 编码或结构无效。') from exc
    after=path.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
        raise ValueError('Cursor 文件读取期间变化，请重新导出静态文件。')
    if len(actors)>1: raise ValueError('Cursor 导出含多个用户或身份不明行；请在官方后台筛选本人后重新导出。')
    if not normalized: return None,[]
    normalized.sort(key=lambda r:json.dumps(r,sort_keys=True,separators=(',',':')))
    sid='cursor:snapshot:'+digest(normalized)
    times=[r['at'] for r in normalized if r['at'] is not None]
    snapshot=dict(id=sid,start=min(times,default=None),end=max(times,default=None),
                  undated=len(times)!=len(normalized),principal=normalized[0]['principal'])
    records=[]
    for index,row in enumerate(normalized):
        records.append(dict(id=sid+':'+str(index),snapshot_id=sid,task_id=sid,
            task_known=False,at=row['at'],model=row['model'],input_tokens=row['input_tokens'],
            output_tokens=row['output_tokens'],total_tokens=row['total_tokens'],granularity='request'))
    return snapshot,records


def read_cursor(path=None):
    root=Path(path).expanduser() if path is not None else Path.home()/'.codex/token-summary/imports/cursor'
    result=dict(platform='cursor',source='cursor_csv',records=[],tasks=[],snapshots=[],
                warnings=[],coverage=dict(complete_history=False,source_available=False))
    if not root.exists():
        result['warnings'].append('未发现 Cursor CSV；请本人登录 Cursor 官方 Dashboard → Usage，导出 CSV 后导入。')
        return result
    if root.is_symlink(): raise ValueError('请指定 Cursor 导出文件本身，不使用符号链接。')
    files=sorted(p for p in root.iterdir() if p.is_file() and p.suffix.casefold()=='.csv' and not p.is_symlink()) if root.is_dir() else [root]
    if any(p.suffix.casefold()!='.csv' for p in files): raise ValueError('Cursor 当前只支持已核验的 Usage CSV 导出。')
    seen=set()
    for file in files:
        snapshot,records=_snapshot(file)
        if snapshot is None or snapshot['id'] in seen: continue
        if any(overlaps(snapshot,old) for old in result['snapshots']):
            raise ValueError('Cursor 不同导出时间范围重叠，缺少请求 ID 无法安全合并；请提供一份一致导出或不重叠范围。')
        seen.add(snapshot['id']);result['snapshots'].append(snapshot);result['records'].extend(records)
    result['coverage']['source_available']=bool(files)
    result['warnings'].extend([
        'Cursor 仅统计已导出范围，不能证明账号累计或完整年度历史。',
        'Cursor CSV 不含可核验的主任务 ID 与标题，记录不参与代表作、任务数量或关键词分析。',
        'Cursor CSV 没有稳定请求 ID；完整快照重复导入只计一次，保留同文件相同行的次数，不合并不同的重叠快照。'])
    if any(s['undated'] for s in result['snapshots']):
        result['warnings'].append('Cursor 有缺少时区或无效日期的记录，仅计入全部记录用量，不进入日期报表。')
    return result
