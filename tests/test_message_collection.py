"""Synthetic archive with no collector, scheduled jobs or model calls."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import sqlite3

from qq_digest.collector.protobuf import make_bytes_field, make_varint_field
from qq_digest.message_collection import collection, original_messages, source_record
from qq_digest.models import GroupConfig, NormalizedMessage
from qq_digest.sender_identity import SenderIdentityResolver
from scripts.audit_message_sources import audit
from tests.test_summary_reading import reading_client, login
from tests.test_sender_identity import identities
from tests.test_ntqq_collector import ntqq_dbs, ntqq_fts_dbs


def sample(mid, text, *, group=11, kind='text', qq=10101, details=None, source='ntqq_fts', seconds=0):
    now = datetime(2026, 12, 15, 15, 30, 0, tzinfo=ZoneInfo('Pacific/Kiritimati')) + timedelta(seconds=seconds)
    return NormalizedMessage(group_id=group, msg_id=str(mid), text=text, sender_qq=qq, timestamp=now,
                             collected_at=now, message_type=kind, content_json=details or {}, source_id=source)


def seed(archive):
    archive.ingest([
        sample(1, '早安', details={'sender_name': '阿诚'}),
        sample(2, '哈哈哈', seconds=1, details={'sender_name': '小陈'}),
        sample(3, '昨天的表格作废，请用今天这版。', details={'sender_name': '阿诚'}, seconds=5),
        sample(4, 'https://example.org/guide', seconds=9, qq=20202, details={
            'sender_card': '资料组 · 小林', 'sender_nickname': '林一', 'sender_name': '资料组 · 小林',
            'attachments': [{'kind': 'image', 'name': '流程图.png', 'path': 'D:/secret/private',
                             'download_path': '/private?sig=hidden'},
                            {'kind': 'file', 'name': r'D:\secret\申请表.xlsx'}]}),
        sample(5, '这是周五提交用的，第二页需要签字。', details={'sender_name': '资料组 · 小林'}, qq=20202, seconds=18),
        sample(6, '转发的聊天记录', kind='forward', seconds=24, details={
            'sender_name': '小夏', 'forward_messages': [{'sender_name': '周老师', 'text': '时间以群公告为准。'}]}),
        sample(7, '不是周四，是周五。', seconds=33, details={'sender_name': '小陈'}),
        sample(8, '上一天的消息', seconds=-86400),
        sample(4, '其他群', group=22, seconds=-100),
    ])


def test_collection_permissions_counts_and_scopes(reading_client):
    client, archive, config = reading_client
    seed(archive)
    path = '/api/message-collection'
    assert client.get(path).status_code == 401
    login(client)
    data = client.get(path).json()
    assert data['group_id'] == 11 and data['day'] == '2026-12-15' and data['total'] == 7
    assert {k:data['counts'][k] for k in ('shares','chatter','other')} == dict(shares=2,chatter=2,other=3)
    assert 'private' not in json.dumps(data) and 'secret' not in json.dumps(data)
    assert '其他群' not in str(data)
    assert client.get(path+'?day=all&group_id=11').json()['total'] == 8
    assert client.get(path+'?day=2026-12-14&group_id=11').json()['total'] == 1
    for section in ('file','image','link'):
        share, = client.get(path, params={'section': section}).json()['results']
        assert share['sender_name']=='资料组 · 小林' and share['sender_nickname']=='林一'
        assert [entry['sender_name'] for entry in share['nearby']] == ['阿诚','资料组 · 小林']
        assert share['links']==['https://example.org/guide']
    for query in ('申请表', '林一', '哈哈哈', '周老师'):
        assert client.get(path,params={'q':query}).json()['total']==1
    item, = client.get(path+'?section=forward').json()['results']
    assert item['sender_name']=='小夏' and item['forwarded'][0]['sender_name']=='周老师'
    for suffix in ('?day=9999-12-31', '?day=2026-02-31', '?page=0', '?section=bogus'):
        assert client.get(path+suffix).status_code == 422
    archive.connection.execute('INSERT INTO market_groups(group_id) VALUES(22)')
    archive.connection.commit()
    assert client.get(path+'?group_id=22').status_code == 404
    assert len(client.get(path).json()['groups']) == 1
    assert client.get(path+'/context?group_id=22&msg_id=4').status_code == 404
    assert client.get(path+'/context?group_id=11&msg_id=4').json()['anchor_id'] == '4'
    assert '群聊收集' in client.get('/bookmarks?view=collection').text
    assert audit(archive.connection,None)['messages']==9


def test_legacy_exact_match_and_private_fields(reading_client, identities):
    _, archive, _ = reading_client
    resolver = SenderIdentityResolver(identities)
    assert resolver.resolve(11,'12345',12345)['sender_card']=='本群名片'
    assert resolver.resolve(22,'12345',12345)['sender_card']=='别群名片'
    assert resolver.resolve(11,'u_unknown',12345)=={'sender_qq':12345}
    src = sample(55,'[图片]',kind='file',qq=None,source='')
    archive.ingest([src])
    row=archive.connection.execute('SELECT * FROM messages').fetchone()
    image = make_bytes_field(40800,make_varint_field(45002,2)+make_bytes_field(45402,b'photo.png'))
    with sqlite3.connect(identities/'nt_msg.db') as db:
        db.execute('CREATE TABLE group_msg_table ("40001" INTEGER PRIMARY KEY,"40020","40021","40027","40033","40050","40800")')
        db.execute('INSERT INTO group_msg_table VALUES (?,?,?,?,?,?,?)',
                   (55,'u_a','11',11,12345,int(src.timestamp.timestamp()),image))
    with original_messages(identities) as original:
        item=source_record(row,resolver,original)
        assert item['verified'] and item['sender_name']=='本群名片' and item['current_nickname']=='昵称'
        assert item['name_source']=='directory' and item['channel']==''
        assert item['attachments'][0]['name']=='photo.png'
        for patch in (dict(group_id=22),dict(msg_id='54'),dict(timestamp=src.timestamp.replace(second=4).isoformat()),
                      dict(sender_qq=23456),dict(content_json='{"sender_uid":"u_b"}')):
            assert not source_record(dict(row,**patch),resolver,original)['verified']
    assert dict(row)==dict(archive.connection.execute('SELECT * FROM messages').fetchone())


def test_missing_names_and_wechat_are_never_qq_guesses(reading_client,identities):
    _,archive,_=reading_client
    archive.upsert_groups([GroupConfig(group_id=-11,name='微信测试')])
    archive.ingest([sample(1,'[图片：内容未读取]',group=-11,kind='file',source='wechat:local:secret',
                           details={'platform':'wechat','wechat':{'media_type':'image','sender_id':'wxid_private'},
                                    'sender_name':'wxid_private','sender_uid':'u_a'}),
                    sample(2,'哈哈哈',kind='reply'),sample(3,'哈哈哈',details={'attachments':[{'kind':'image'}]}),
                    sample(4,'[图片]',kind='file'),sample(5,'[语音]',kind='file')])
    data=collection(archive,zone_name='UTC',db_dir=identities,group_id=-11)
    item,=data['results']
    assert item['platform']=='微信' and not item['sender_qq'] and not item['sender_name']
    assert 'secret' not in str(data) and 'wxid_private' not in str(data)
    assert item['tags']==['image']
    result=collection(archive,zone_name='UTC',group_id=11)
    assert result['counts'].get('chatter',0)==0 and result['counts']['image']==2
    assert result['counts']['audio']==1


def test_paging_and_no_archive_writes(reading_client):
    _,archive,_=reading_client
    archive.ingest([sample(i,'哈哈哈' if i%2 else '改到周五',seconds=i) for i in range(85)])
    before=archive.connection.total_changes
    pages=[collection(archive,zone_name='UTC',page=p) for p in (1,2,3)]
    assert [len(p['results']) for p in pages]==[40,40,5]
    assert len({r['msg_id'] for p in pages for r in p['results']})==85
    assert archive.connection.total_changes==before


def test_fts_does_not_skip_new_messages_after_an_old_row(ntqq_fts_dbs):
    from qq_digest.collector.ntqq import NTQQCollector
    with sqlite3.connect(ntqq_fts_dbs/'group_msg_fts.db') as db:
        db.execute('UPDATE group_msg_fts SET "40050"=1 WHERE "40001"=8201')
    start=datetime(2025,10,7,tzinfo=timezone.utc)
    rows=list(NTQQCollector(ntqq_fts_dbs).collect(100,start,start+timedelta(days=1)))
    assert any(m.msg_id=='8101' for m in rows)


def test_conflicting_recollection_cannot_attach_someone_elses_file(reading_client):
    _, archive, _ = reading_client
    first = sample(1, '最初的原文', details={'sender_uid':'u_first','sender_name':'小林'})
    archive.ingest([first])
    for changes in (dict(qq=98765),dict(seconds=1),dict(qq=None)):
        archive.ingest([sample(1,'别人的附件',details={'sender_uid':'u_other','sender_name':'阿诚',
                          'attachments':[{'kind':'file','name':'other.pdf'}]},**changes)])
    item, = collection(archive, zone_name='UTC')['results']
    assert item['text']=='最初的原文' and item['sender_name']=='小林' and not item['attachments']
