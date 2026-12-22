"""Read-only, source-first view of archived messages. No report or model dependency."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path, PureWindowsPath
import re
from zoneinfo import ZoneInfo

from .attachment_sources import attachment_id, attachment_references, attachment_refs
from .forward_sources import forward_records
from .message_context import message_context
from .report_sources import source_urls
from .sender_identity import SenderIdentityResolver, _metadata, _name, _qq, same_sender

CHANNELS = {
    'ntqq_fts': 'QQ 消息索引', 'ntqq_message': 'QQ 消息库',
    'ntqq_media_index': 'QQ 图片索引', 'ntqq_message_media': 'QQ 媒体快照',
}
_SMALL_TALK = re.compile(r'(?:哈{2,}|嘿{2,}|嘻{2,}|早[啊呀安]?|晚安|午安|[嗯]{2,}|路过|冒泡|打卡冒泡|[+＋]1|(?:\[表情\])+)[！!~～。…]*')
_MEDIA = {'image': '图片', 'file': '文件', 'audio': '语音', 'video': '视频', 'sticker': '表情'}
PAGE_SIZE = 40


@lru_cache(maxsize=1)
def _directory(path, stamp):
    return SenderIdentityResolver(path)


def directory(db_dir):
    if not db_dir:
        return None
    path = Path(db_dir).resolve()
    stamp = []
    for name in ('group_info.db', 'profile_info.db', 'nt_msg.db'):
        try:
            stat = (path / name).stat()
            stamp.append((stat.st_size, stat.st_mtime_ns))
        except OSError:
            stamp.append(None)
    return _directory(path, tuple(stamp)) if any(stamp) else None


def _sender(row, meta, wechat, resolver):
    archived = _name(meta.get('sender_name'))
    card, nick = _name(meta.get('sender_card')), _name(meta.get('sender_nickname'))
    number = None if wechat else _qq(row['sender_qq'])
    uid = meta.get('sender_uid', '')
    if wechat:
        details = meta.get('wechat')
        if isinstance(details, dict) and archived == details.get('sender_id'):
            archived = ''
        if archived == '未知成员':
            archived = ''
    elif number and archived == str(number):
        archived = ''
    current = {}
    if not wechat and resolver and row['message_type'] != 'system':
        current = resolver.resolve(row['group_id'], uid, number)
    name = card or archived or nick or current.get('sender_name', '')
    return dict(sender_name=name, sender_qq=number or current.get('sender_qq'),
                sender_card=card, sender_nickname=nick, sender_remark=_name(meta.get('sender_remark')),
                archived_name=archived,
                current_card=current.get('sender_card', ''), current_nickname=current.get('sender_nickname', ''),
                name_source=('archive' if card or archived or nick else 'directory' if name else 'unknown'))


def _attachments(meta):
    items = []
    for ref in attachment_references(meta):
        kind = ref['kind']
        name = _name(ref.get('name'))
        if '://' in name or '?' in name:
            name = ''
        items.append(dict(kind=kind, name=PureWindowsPath(name).name or _MEDIA[kind],
                          source=CHANNELS.get(ref.get('origin'), '') if isinstance(ref.get('origin'), str) else '',
                          attachment_id=attachment_id(ref)))
    details = meta.get('wechat')
    kind = details.get('media_type') if isinstance(details, dict) else None
    if not items and isinstance(kind, str) and kind in _MEDIA:
        items.append(dict(kind=kind, name=_MEDIA[kind], source='微信本地归档'))
    return items


def _links(text, meta):
    urls = meta.get('links')
    structured = [meta.get('url'), *(urls if isinstance(urls, list) else ())]
    return list(dict.fromkeys(
        url for value in (text, *structured) if isinstance(value, str) for url in source_urls(value)
    ))


def _forwarded(nodes, depth=0):
    if not isinstance(nodes, list) or depth > 4:
        return
    for node in nodes:
        if not isinstance(node, dict):
            continue
        text = node.get('text') if isinstance(node.get('text'), str) else ''
        refs = _attachments(node)
        links = _links(text, node)
        if text or refs or links:
            yield dict(sender_name=_name(node.get('sender_name')), sender_qq=_qq(node.get('sender_qq')),
                       text=text, links=links, attachments=refs, timestamp=_name(node.get('timestamp'))[:60])
        yield from _forwarded(node.get('forward_messages'), depth + 1)


@contextmanager
def original_messages(db_dir):
    """An absent or older QQ snapshot must never prevent reading the archive."""
    path = Path(db_dir) / 'nt_msg.db' if db_dir else None
    db = None
    if path and path.is_file():
        try:
            db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)
            columns = {r[1] for r in db.execute('PRAGMA table_info(group_msg_table)')}
            if not {'40001','40020','40021','40027','40033','40050','40800'} <= columns:
                db.close()
                db = None
        except (OSError, sqlite3.Error):
            if db:
                db.close()
            db = None
    try:
        yield db
    finally:
        if db:
            db.close()


def _verify_legacy(row, meta, db):
    mid = row['msg_id']
    if not re.fullmatch(r'[1-9][0-9]{0,18}', mid) or int(mid) >= 2**63:
        return None
    timestamp = datetime.fromisoformat(row['timestamp']).timestamp()
    if not timestamp.is_integer():
        return None
    try:
        hit = db.execute(
            'SELECT "40020","40033","40800" FROM group_msg_table WHERE "40001"=? AND "40021"=? '
            'AND "40027"=? AND "40050"=?',
            (int(mid), str(row['group_id']), row['group_id'], int(timestamp))).fetchone()
    except sqlite3.Error:
        return None
    if not hit or not same_sender(meta, row['sender_qq'], {'sender_uid': hit[0]}, _qq(hit[1])):
        return None
    if not meta.get('sender_uid'):
        meta['sender_uid'] = hit[0] or ''
    if isinstance(hit[2], bytes) and len(hit[2]) <= 4 * 1024 * 1024:
        try:
            if not meta.get('attachments'):
                meta['attachments'] = [dict(ref, origin='ntqq_message') for ref in attachment_refs(hit[2])]
            if not meta.get('forward_messages'):
                meta['forward_messages'] = forward_records(hit[2])
        except (IndexError, TypeError, ValueError):
            meta['attachment_source_unavailable'] = True
    return dict(row, sender_qq=row['sender_qq'] or _qq(hit[1]))


def source_record(row, resolver=None, original=None):
    """Expose allowlisted provenance only, never raw JSON, local paths or account bindings."""
    meta = _metadata(row['content_json'])
    wechat = row['group_id'] < 0 or meta.get('platform') == 'wechat' or row['source_id'].startswith('wechat:')
    verified = None
    if original is not None and not wechat and not row['source_id']:
        verified = _verify_legacy(row, meta, original)
    identity = _sender(verified or row, meta, wechat, resolver)
    media = _attachments(meta)
    forwarded = list(_forwarded(meta.get('forward_messages')))
    text = row['text']
    links = _links(text, meta)
    tags = {item['kind'] for item in media}
    if links or row['message_type'] == 'link':
        tags.add('link')
    if forwarded or row['message_type'] == 'forward':
        tags.add('forward')
    if not media and row['message_type'] == 'file':
        tags.add({'[图片]': 'image', '[文件]': 'file', '[语音]': 'audio',
                  '[视频]': 'video'}.get(text.strip(), 'attachment'))
    if tags:
        section = 'shares'
    elif row['message_type'] == 'text' and _SMALL_TALK.fullmatch(text.strip()):
        section = 'chatter'
    else:
        section = 'other'
    channel = '微信本地归档' if wechat and row['source_id'].startswith('wechat:') else CHANNELS.get(row['source_id'], '')
    return dict(group_id=row['group_id'], msg_id=row['msg_id'], platform='微信' if wechat else 'QQ',
                timestamp=row['timestamp'], collected_at=row['collected_at'], channel=channel, verified=bool(verified),
                message_type=row['message_type'], text=text, links=links, attachments=media,
                forwarded=forwarded, section=section, tags=sorted(tags),
                incomplete=meta.get('attachment_source_unavailable') is True, **identity)


def _matches(item, query):
    if not query:
        return True
    words = [item[k] for k in ('text', 'sender_name', 'sender_card', 'sender_nickname', 'sender_remark', 'archived_name',
                               'current_card', 'current_nickname', 'sender_qq', 'msg_id')]
    for record in [item, *item['forwarded']]:
        words.extend(ref['name'] for ref in record['attachments'])
        words.extend(record['links'])
        words.extend([record['sender_name'], record['text']])
    return any(query in str(value).casefold() for value in words if value)


def collection(archive, *, zone_name, db_dir='', group_id=None, day=None, section='all', q='', page=1):
    zone = ZoneInfo(zone_name)
    db = archive.connection
    groups = [dict(row) for row in db.execute("""
        SELECT g.group_id,g.name,(SELECT MAX(timestamp) FROM messages WHERE group_id=g.group_id) latest
        FROM groups g WHERE NOT EXISTS (SELECT 1 FROM market_groups s WHERE s.group_id=g.group_id)
        ORDER BY latest DESC,g.group_id""")]
    if group_id is None and groups:
        group_id = groups[0]['group_id']
    selected = next((g for g in groups if g['group_id'] == group_id), None)
    if group_id is not None and not selected:
        raise LookupError('找不到该群的普通消息归档')
    if day is None:
        day = (datetime.fromisoformat(selected['latest']).astimezone(zone).date()
               if selected and selected['latest'] else datetime.now(zone).date()).isoformat()
    params = [group_id]
    where = 'group_id=?'
    if day != 'all':
        first = date.fromisoformat(day)
        if first.isoformat() != day:
            raise ValueError('日期格式错误')
        where += ' AND timestamp>=? AND timestamp<?'
        params.extend(datetime.combine(d, time.min, zone).astimezone(timezone.utc).isoformat()
                      for d in (first, first + timedelta(days=1)))
    resolver = directory(db_dir) if group_id and group_id > 0 else None
    query = q.strip().casefold()
    counts = Counter()
    results = []
    start = (page - 1) * PAGE_SIZE
    with original_messages(db_dir if resolver else '') as original:
        cursor = db.execute(f'SELECT * FROM messages WHERE {where} ORDER BY timestamp DESC,msg_id DESC', params)
        for row in cursor:
            item = source_record(row, resolver, original)
            if not _matches(item, query):
                continue
            categories = {'all', item['section'], *item['tags']}
            if not item['sender_name'] and item['message_type'] != 'system':
                categories.add('unnamed')
            if not item['channel'] and not item['verified']:
                categories.add('untraced')
            counts.update(categories)
            if section in categories and start < counts[section] <= start + PAGE_SIZE:
                results.append(item)
        for item in results:
            item['time'] = datetime.fromisoformat(item['timestamp']).astimezone(zone).strftime('%Y-%m-%d %H:%M:%S')
            item['group_name'] = selected['name']
            if item['section'] == 'shares':
                item['nearby'] = nearby_text(db, item, resolver, original)
    return dict(groups=groups, group_id=group_id, day=day, section=section, page=page, timezone=zone_name,
                page_size=PAGE_SIZE, counts=dict(counts), total=counts[section], results=results)


def collection_context(archive, *, db_dir, group_id, msg_id, direction, cursor):
    if not -(2**63) <= group_id < 2**63 or not archive.connection.execute(
        'SELECT 1 FROM groups WHERE group_id=? AND NOT EXISTS '
        '(SELECT 1 FROM market_groups WHERE group_id=?)', (group_id, group_id)
    ).fetchone():
        raise LookupError('找不到该群的普通消息归档')
    resolver = directory(db_dir) if group_id > 0 else None
    with original_messages(db_dir if resolver else '') as original:
        def identity(row):
            record = source_record(row, resolver, original)
            return {k:record[k] for k in ('sender_name', 'sender_qq', 'name_source', 'message_type')}
        return message_context(archive, group_id, msg_id, direction=direction, cursor=cursor, identity=identity)


def nearby_text(db, item, resolver=None, original=None):
    # Adjacency is context only, never evidence of authorship or purpose.
    nearby = []
    instant = datetime.fromisoformat(item['timestamp'])
    for op, order in (('<', 'DESC'), ('>', 'ASC')):
        row = db.execute(f"""SELECT * FROM messages WHERE group_id=? AND (timestamp,msg_id){op}(?,?)
                          ORDER BY timestamp {order},msg_id {order} LIMIT 1""",
                         (item['group_id'], item['timestamp'], item['msg_id'])).fetchone()
        if row and abs(datetime.fromisoformat(row['timestamp']) - instant) <= timedelta(minutes=3):
            other = source_record(row, resolver, original)
            if other['section'] == 'other' and other['text'].strip():
                nearby.append({k: other[k] for k in ('msg_id', 'sender_name', 'sender_qq', 'timestamp', 'text')})
    return nearby
