from datetime import datetime, timezone
import json
import sqlite3
import pytest
from qq_digest.archive import Archive
from qq_digest.collector.wechat import WeChatArchiveCollector, bind_wechat_sources
from tests.test_wechat_collector import source_fixture

MEDIA = [(3, 'image', 'file', '[图片：内容未读取]'),
         (34, 'audio', 'file', '[语音：内容未读取]'),
         (43, 'video', 'file', '[视频：内容未读取]'),
         (47, 'sticker', 'unknown', '[表情：内容未读取]')]
XML = 'wx-member:\n<msg><img token="synthetic-protocol-only"/></msg>'

def collect(source):
    return list(WeChatArchiveCollector(source).collect(-1,
        datetime(2026,11,20,tzinfo=timezone.utc), datetime(2026,11,22,tzinfo=timezone.utc)))

def media_xml(raw_type):
    tag={3:'img',34:'voicemsg',43:'videomsg',47:'emoji'}[raw_type & 0xffffffff]
    return f'wx-member:\n<msg><{tag} token="synthetic-protocol-only"/></msg>'

def set_media(source, raw_type):
    with sqlite3.connect(source.archive_path) as db:
        db.execute('UPDATE archive_messages SET content=?,raw_json=?',
            (media_xml(raw_type),json.dumps({'rawlocal_type':raw_type})))

@pytest.mark.parametrize('raw_type,media_type,kind,text', MEDIA)
def test_media_is_explicitly_unread_without_protocol_text(tmp_path,raw_type,media_type,kind,text):
    source=source_fixture(tmp_path);set_media(source,(7<<32)|raw_type)
    before=source.archive_path.read_bytes();messages=collect(source)
    assert source.archive_path.read_bytes()==before
    assert all(m.message_type==kind and m.text==text for m in messages)
    assert all(m.content_json['wechat']['media_type']==media_type for m in messages)
    assert all('synthetic-protocol-only' not in m.text for m in messages)

@pytest.mark.parametrize('raw_type,media_type,kind,text', MEDIA)
def test_reingest_repairs_only_legacy_media_body_and_search_index(tmp_path,raw_type,media_type,kind,text):
    source=source_fixture(tmp_path);set_media(source,raw_type);messages=collect(source)
    legacy=[]
    for m in messages:
        payload=json.loads(json.dumps(m.content_json));payload['wechat'].pop('media_type',None)
        legacy.append(m.model_copy(update={'message_type':'unknown','text':media_xml(raw_type),'content_json':payload}))
    a=Archive.open(tmp_path/'digest.sqlite')
    try:
        bind_wechat_sources(a,[source])
        assert a.ingest(legacy).inserted==2
        from qq_digest.search import search_archive
        from qq_digest.message_search import search_tokens
        assert search_archive(a,query='synthetic-protocol-only',group_id=-1,kind='message')['total']==2
        match=lambda query:a.connection.execute('SELECT count(*) FROM message_search_fts WHERE message_search_fts MATCH ?',(search_tokens(query),)).fetchone()[0]
        assert match('synthetic-protocol-only')==2
        fields='rowid,msg_id,group_id,sender_qq,timestamp,raw_digest,source_id,device_id,collected_at'
        before=[tuple(r) for r in a.connection.execute('SELECT '+fields+' FROM messages ORDER BY msg_id')]
        result=a.ingest(messages)
        assert result.inserted==0 and result.skipped==2
        rows=a.connection.execute('SELECT message_type,text,content_json FROM messages').fetchall()
        assert all(r['message_type']==kind and r['text']==text for r in rows)
        assert all(json.loads(r['content_json'])['wechat']['media_type']==media_type for r in rows)
        assert [tuple(r) for r in a.connection.execute('SELECT '+fields+' FROM messages ORDER BY msg_id')]==before
        from qq_digest.search import search_archive
        assert search_archive(a,query='synthetic-protocol-only',group_id=-1,kind='message')['total']==0
        assert match('synthetic-protocol-only')==0
        assert match('内容未读取')==2
        assert search_archive(a,query='内容未读取',group_id=-1,kind='message')['total']==2
        a.ingest(messages)
        assert [tuple(r) for r in a.connection.execute('SELECT '+fields+' FROM messages ORDER BY msg_id')]==before
    finally:a.close()

@pytest.mark.parametrize('boundary', ['source','fingerprint','platform','native_sender','known_text','unknown_valid_text'])
def test_legacy_media_repair_does_not_cross_trust_boundary(tmp_path,boundary):
    source=source_fixture(tmp_path);set_media(source,3);message=collect(source)[0]
    payload=json.loads(json.dumps(message.content_json));payload['wechat'].pop('media_type',None)
    changes={'message_type':'unknown','text':XML,'content_json':payload}
    if boundary=='source':changes['source_id']='other-source'
    if boundary=='fingerprint':changes['raw_digest']='other-fingerprint'
    if boundary=='platform':payload['platform']='qq'
    if boundary=='native_sender':payload['wechat']['sender_id']='other-member'
    if boundary=='known_text':changes['message_type']='text'
    if boundary=='unknown_valid_text':changes['text']='Synthetic verified transcript'
    a=Archive.open(tmp_path/'digest.sqlite')
    try:
        a.ingest([message.model_copy(update=changes)]);a.ingest([message])
        row=a.connection.execute('SELECT text,message_type FROM messages').fetchone()
        assert row['text']==changes['text'] and row['message_type']==changes['message_type']
    finally:a.close()

@pytest.mark.parametrize('raw_type', [3,34,43,47])
def test_native_media_with_extracted_text_keeps_that_text(tmp_path,raw_type):
    source=source_fixture(tmp_path)
    with sqlite3.connect(source.archive_path) as db:
        db.execute('UPDATE archive_messages SET content=?,raw_json=?',
            ('Synthetic verified transcript',json.dumps({'rawlocal_type':raw_type})))
    messages=collect(source)
    assert all(m.text=='Synthetic verified transcript' for m in messages)
    assert all('media_type' not in m.content_json['wechat'] for m in messages)

@pytest.mark.parametrize('xml', [
    '<msg><voicemsg/>Synthetic verified transcript</msg>',
    '<msg><voicemsg>Synthetic verified transcript</voicemsg></msg>',
    '<msg><voicemsg/><transcript>Synthetic verified transcript</transcript></msg>',
    '<msg><voicemsg transcript="Synthetic verified transcript"/></msg>'])
def test_visible_transcript_inside_media_xml_is_preserved(tmp_path,xml):
    source=source_fixture(tmp_path)
    with sqlite3.connect(source.archive_path) as db:
        db.execute('UPDATE archive_messages SET content=?,raw_json=?',(xml,json.dumps({'rawlocal_type':34})))
    messages=collect(source)
    assert all(m.text==xml and 'media_type' not in m.content_json['wechat'] for m in messages)
    # Legacy unknown body is also protected against a later pure-protocol read.
    a=Archive.open(tmp_path/'digest.sqlite')
    try:
        a.ingest(messages);set_media(source,34);a.ingest(collect(source))
        assert all(r[0]==xml for r in a.connection.execute('select text from messages'))
    finally:a.close()

def test_known_opaque_protocol_fields_are_not_visible_content(tmp_path):
    source=source_fixture(tmp_path)
    xml='<msg><img><secHashInfoBase64>c3ludGhldGlj</secHashInfoBase64></img><live><duration>123</duration><size>456</size></live></msg>'
    with sqlite3.connect(source.archive_path) as db:
        db.execute('UPDATE archive_messages SET content=?,raw_json=?',(xml,json.dumps({'rawlocal_type':3})))
    assert all(m.text=='[图片：内容未读取]' for m in collect(source))

@pytest.mark.parametrize('suffix', ['<caption>Useful caption</caption>', '<size>Useful text</size>'])
def test_unknown_visible_xml_fields_are_preserved(tmp_path,suffix):
    source=source_fixture(tmp_path);xml='<msg><img/>'+suffix+'</msg>'
    with sqlite3.connect(source.archive_path) as db:
        db.execute('UPDATE archive_messages SET content=?,raw_json=?',(xml,json.dumps({'rawlocal_type':3})))
    assert all(m.text==xml and 'media_type' not in m.content_json['wechat'] for m in collect(source))
