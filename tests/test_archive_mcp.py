import asyncio
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import pytest
from PIL import Image

pytest.importorskip('mcp.server.mcpserver')
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from qq_digest.archive import Archive
from qq_digest.archive_mcp import read_archive
from qq_digest.collector.protobuf import make_bytes_field, make_varint_field
from qq_digest.collector.wechat import bind_wechat_sources
from qq_digest.config import load_config
from qq_digest.forward_sources import forward_records
from qq_digest.models import GroupConfig, NormalizedMessage
from qq_digest.storage_files import activity_lock
from tests.test_qq_wechat_reader import make_qq
from tests.test_wechat_collector import source_fixture


@asynccontextmanager
async def archive_session(config_path, download_dir=None):
    args = ['-B', '-m', 'qq_digest.archive_mcp', '--config', str(config_path)]
    if download_dir is not None:
        args.extend(['--download-dir', str(download_dir), '--attachment-root', str(config_path.parent / 'originals')])
    command = StdioServerParameters(
        command=sys.executable,
        args=args,
        cwd=Path(__file__).resolve().parents[1],
    )
    async with stdio_client(command) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=15) as session:
            await session.initialize()
            yield session


async def call(session, tool, **args):
    result = await session.call_tool(tool, args)
    assert not result.is_error, result.content
    return result.structured_content


@pytest.fixture
def config_path(tmp_path):
    path = tmp_path / 'config.yaml'
    path.write_text(json.dumps({'security': {'web_password_hash': 'x' * 32},
                                'ai': {'model': 'test'}}), encoding='utf-8')
    archive = Archive.open(tmp_path / 'archive' / 'archive.sqlite')
    archive.upsert_groups([GroupConfig(group_id=7, name='合成群'),
                           GroupConfig(group_id=-8, name='微信合成群', enabled=False)])
    midnight = datetime(2026, 12, 19, 16, tzinfo=timezone.utc)

    def message(group_id, msg_id, timestamp, text, **meta):
        return NormalizedMessage(group_id=group_id, msg_id=msg_id, text=text,
                                 timestamp=timestamp, collected_at=timestamp, message_type='text',
                                 content_json=meta, sender_qq=1234 if group_id > 0 else None)

    archive.ingest([
        message(7, 'earlier', midnight - timedelta(seconds=1), '任务旧版'),
        message(7, 'anchor', midnight, '任务地址 https://example.com/', sender_card='群内名字',
                sender_nickname='个人昵称',
                attachments=[{'kind': 'file', 'name': r'D:\private\example.txt', 'key': 'test'}]),
        message(7, 'later', midnight + timedelta(seconds=1), '已收到'),
        message(-8, 'anchor', midnight, '任务更新', sender_name='归档署名'),
    ])
    archive.close()
    return path


def test_archive_connection_never_migrates_or_writes(config_path):
    with read_archive(config_path) as (archive, zone):
        assert zone == 'Asia/Shanghai'
        assert archive.connection.execute('PRAGMA query_only').fetchone()[0] == 1
        archive.connection.execute('PRAGMA query_only=OFF')
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            archive.connection.execute('CREATE TABLE probe(n)')


def test_stdio_archive_tools(config_path):
    async def run():
        command = StdioServerParameters(
            command=sys.executable,
            args=['-B', '-m', 'qq_digest.archive_mcp', '--config', str(config_path)],
            cwd=Path(__file__).resolve().parents[1],
        )
        async with stdio_client(command) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=15) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert {t.name for t in tools} == {
                    'list_groups', 'search_messages', 'get_message_context', 'search_shares',
                    'update_messages', 'download_attachment', 'start_collection',
                }
                assert {t.name for t in tools if not t.annotations.read_only_hint} == {
                    'update_messages', 'download_attachment', 'start_collection',
                }

                async def call(tool_name, **args):
                    result = await session.call_tool(tool_name, args)
                    assert not result.is_error, result.content
                    return result.structured_content

                groups = await call('list_groups', name='微信')
                assert groups['total'] == 1 and groups['groups'][0]['group_id'] == -8
                assert not groups['groups'][0]['collection_enabled']
                found = await call('search_messages', query='任务', date_from='2026-12-20')
                assert found['total'] == 2 and {x['group_id'] for x in found['results']} == {7, -8}
                assert all(x['msg_id'] == 'anchor' and 'snippet' in x and 'text' not in x for x in found['results'])
                day = await call('search_messages', group_id=7, date_from='2026-12-20', page_size=1)
                assert day['total'] == 2 and day['results'][0]['msg_id'] == 'later'
                assert (await session.call_tool('search_messages', {})).is_error
                nearby = await call('get_message_context', group_id=7, msg_id='anchor')
                assert [x['msg_id'] for x in nearby['messages']] == ['earlier', 'anchor', 'later']
                anchor = nearby['messages'][1]
                assert anchor['sender_name'] == anchor['sender_card'] == '群内名字'
                assert anchor['sender_nickname'] == '个人昵称'
                assert anchor['links'] == ['https://example.com/']
                assert anchor['attachments'][0]['name'] == 'example.txt'
                assert 'content_json' not in anchor and 'images' not in anchor
                assert (await session.call_tool('get_message_context', {
                    'group_id': 7, 'msg_id': 'anchor', 'direction': 'after', 'cursor': 'missing',
                })).is_error

    asyncio.run(run())


def test_start_collection_starts_qq_worker_and_stale_wechat_task(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from qq_digest import collector_startup as startup

    exe = tmp_path / 'QQDigestDesktop.exe'
    exe.write_bytes(b'')
    monkeypatch.setattr(startup, '_desktop_executable', lambda: exe)
    worker = {'running': False, 'registered': True, 'enabled': []}
    monkeypatch.setattr(startup.background_sync, 'running', lambda path: worker['running'])
    monkeypatch.setattr(startup.background_sync, 'registered', lambda path: worker['registered'])

    def enable(path, value):
        worker['enabled'].append((path, value))
        worker['running'] = value
        return value

    monkeypatch.setattr(startup.background_sync, 'set_enabled', enable)
    status = tmp_path / 'status.json'
    status.write_text(json.dumps({'state': 'paused', 'updated_at': '2026-12-20T00:00:00+00:00'}))
    config = SimpleNamespace(wechat_sources=[SimpleNamespace(archive_path=str(tmp_path / 'archive.sqlite'))])
    health = {'value': False}
    monkeypatch.setattr(startup, '_wechat_healthy', lambda paths: health['value'])
    runs = []

    def fake_schtasks(args, **kwargs):
        runs.append(args)
        health['value'] = True
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(startup.subprocess, 'run', fake_schtasks)
    monkeypatch.setattr(startup.time, 'sleep', lambda seconds: None)

    result = startup.start_collection(config)
    assert result['ok'] is True
    assert worker['enabled'] == [(exe, True)]
    assert result['qq'] == {'running': True, 'autostart': True, 'changed': True}
    assert runs == [['schtasks.exe', '/Run', '/TN', 'QQDigest-WeChatArchive']]
    assert result['wechat']['configured'] is True
    assert result['wechat']['running'] is True and result['wechat']['changed'] is True


def test_start_collection_is_a_noop_when_collectors_are_already_running(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from qq_digest import collector_startup as startup

    monkeypatch.setattr(startup, '_desktop_executable', lambda: tmp_path / 'QQDigestDesktop.exe')
    monkeypatch.setattr(startup.background_sync, 'running', lambda path: True)
    monkeypatch.setattr(startup.background_sync, 'registered', lambda path: True)
    monkeypatch.setattr(startup.background_sync, 'set_enabled',
                        lambda *args: (_ for _ in ()).throw(AssertionError('should not write')))
    monkeypatch.setattr(startup, '_wechat_healthy', lambda paths: True)
    status = tmp_path / 'status.json'
    status.write_text(json.dumps({'state': 'running', 'updated_at': '2026-12-20T00:00:00+00:00'}))
    config = SimpleNamespace(wechat_sources=[SimpleNamespace(archive_path=str(tmp_path / 'archive.sqlite'))])
    result = startup.start_collection(config)
    assert result['ok'] is True
    assert result['qq'] == {'running': True, 'autostart': True, 'changed': False}
    assert result['wechat']['running'] is True and result['wechat']['changed'] is False


def test_start_collection_without_wechat_sources_skips_wechat(monkeypatch):
    from types import SimpleNamespace
    from qq_digest import collector_startup as startup

    monkeypatch.setattr(startup, '_desktop_executable', lambda: object())
    monkeypatch.setattr(startup.background_sync, 'running', lambda path: True)
    monkeypatch.setattr(startup.background_sync, 'registered', lambda path: True)
    result = startup.start_collection(SimpleNamespace(wechat_sources=[]))
    assert result['ok'] is True
    assert result['wechat'] == {'configured': False, 'running': False, 'changed': False}


def test_search_shares_by_filename_sender_and_forwarded_link(config_path):
    moment = datetime(2026, 12, 20, 1, tzinfo=timezone.utc)
    archive_path = config_path.parent / 'archive' / 'archive.sqlite'
    archive = Archive.open(archive_path)
    try:
        archive.ingest([
            NormalizedMessage(group_id=7, msg_id='file', timestamp=moment, collected_at=moment,
                              message_type='file', text='材料在这里',
                              content_json={'sender_card': '分享者', 'attachments': [
                                  {'kind': 'file', 'name': r'D:\private\报名表.PDF', 'path': 'private-path'},
                              ]}),
            NormalizedMessage(group_id=7, msg_id='comment', timestamp=moment + timedelta(minutes=1),
                              collected_at=moment, text='这是最后一版'),
            NormalizedMessage(group_id=7, msg_id='forward', timestamp=moment + timedelta(minutes=2),
                              collected_at=moment, message_type='forward', text='转发记录',
                              content_json={'sender_name': '转发者', 'forward_messages': [
                                  {'sender_name': '原作者', 'text': '入口 https://example.org/registration'},
                                  {'sender_name': '原作者', 'text': '', 'attachments': [
                                      {'kind': 'image', 'name': 'guide.png'},
                                  ]},
                              ]}),
            NormalizedMessage(group_id=7, msg_id='hidden-link', timestamp=moment + timedelta(minutes=3),
                              collected_at=moment, message_type='link', text='报名入口',
                              content_json={'links': ['https://example.org/metadata-only']}),
            NormalizedMessage(group_id=-8, msg_id='other-group', timestamp=moment, collected_at=moment,
                              message_type='file', content_json={'attachments': [
                                  {'kind': 'file', 'name': '报名表.pdf'},
                              ]}),
        ])
    finally:
        archive.close()

    async def run():
        async with archive_session(config_path) as session:
            args = {'group_id': 7, 'date_from': '2026-12-20', 'date_to': '2026-12-20'}
            files = await call(session, 'search_shares', **args, kind='file', extension='pdf',
                               query='报名', sender='分享者')
            assert files['total'] == 1
            result = files['results'][0]
            assert result['msg_id'] == 'file' and result['sender_name'] == '分享者'
            assert result['attachments'][0]['name'] == '报名表.PDF'
            assert result['nearby'][0]['text'] == '这是最后一版'
            assert 'private' not in json.dumps(files)
            wrong_sender = await call(session, 'search_shares', **args, kind='file', sender='别人')
            assert wrong_sender['total'] == 0
            linked = await call(session, 'search_shares', **args, kind='link', query='example.org/registration')
            assert linked['total'] == 1
            assert linked['results'][0]['sender_name'] == '转发者'
            assert linked['results'][0]['forwarded'][0]['sender_name'] == '原作者'
            assert linked['results'][0]['forwarded'][0]['links'] == ['https://example.org/registration']
            hidden = await call(session, 'search_shares', **args, kind='link', query='metadata-only')
            assert hidden['results'][0]['msg_id'] == 'hidden-link'
            pictures = await call(session, 'search_shares', **args, kind='image')
            assert pictures['total'] == 1 and pictures['results'][0]['msg_id'] == 'forward'
            first = await call(session, 'search_shares', **args, kind='file', page_size=1)
            second = await call(session, 'search_shares', **args, kind='file', page_size=1, page=2)
            assert first['total'] == second['total'] == 2
            assert first['results'][0]['msg_id'] == 'file' and second['results'][0]['msg_id'] == 'anchor'

    asyncio.run(run())


def test_update_imports_bound_wechat_group_and_reports_stale_source(config_path):
    root = config_path.parent
    source = source_fixture(root)
    (root / 'status.json').write_text(json.dumps({
        'state': 'running', 'updated_at': '2026-11-21T00:00:00+00:00',
    }), encoding='utf-8')
    raw = json.loads(config_path.read_text(encoding='utf-8'))
    raw['wechat_sources'] = [source.model_dump(mode='json')]
    config_path.write_text(json.dumps(raw), encoding='utf-8')
    config = load_config(config_path, create_dirs=False)
    original = root / 'originals' / '2026-12' / '报名资料.pdf'
    original.parent.mkdir(parents=True)
    original.write_bytes(b'synthetic wechat PDF')
    digest = hashlib.md5(original.read_bytes()).hexdigest()
    with closing(sqlite3.connect(source.archive_path)) as db:
        db.execute("UPDATE archive_messages SET content=?,raw_json=? WHERE group_id=? AND shard='a.db'", (
            '<msg><appmsg><type>6</type><title>报名资料.pdf</title><appattach>'
            f'<filemd5>{digest}</filemd5></appattach></appmsg></msg>',
            json.dumps({'rawlocal_type': 49}), source.native_group_id,
        ))
        db.commit()
    archive = Archive.open(config.archive_path)
    try:
        bind_wechat_sources(archive, config.wechat_sources)
    finally:
        archive.close()

    async def run():
        async with archive_session(config_path, root / 'downloaded') as session:
            args = {'group_id': -1, 'date_from': '2026-11-21', 'date_to': '2026-11-21'}
            with activity_lock(root):
                busy = await call(session, 'update_messages', **args)
            assert busy['status'] == 'busy'
            first = await call(session, 'update_messages', **args)
            assert (first['status'], first['inserted'], first['skipped']) == ('success', 2, 0)
            assert first['wechat_source_state'] == 'stale'
            second = await call(session, 'update_messages', **args)
            assert (second['inserted'], second['skipped']) == (0, 2)
            group = (await call(session, 'list_groups', name=source.name))['groups'][0]
            assert group['last_import_at'] and group['last_sync_at'] is None
            records = await call(session, 'search_messages', group_id=-1, date_from='2026-11-21')
            assert records['total'] == 2
            shares = await call(session, 'search_shares', group_id=-1, extension='.pdf', query='报名资料')
            assert shares['total'] == 1
            item = shares['results'][0]
            saved = await call(session, 'download_attachment', group_id=-1, msg_id=item['msg_id'],
                               attachment_id=item['attachments'][0]['attachment_id'])
            assert Path(saved['path']).read_bytes() == b'synthetic wechat PDF'
            assert (await session.call_tool('update_messages', {'group_id': -8})).is_error
            assert (await session.call_tool('update_messages', {'group_id': 0})).is_error

    asyncio.run(run())
    with closing(sqlite3.connect(config.archive_path)) as db:
        assert db.execute('SELECT COUNT(*) FROM messages').fetchone()[0] == 6
        assert db.execute('SELECT last_timestamp FROM sync_state WHERE group_id=-1').fetchone()[0] is None


def test_update_qq_imports_already_readable_source(config_path):
    root = config_path.parent
    qq = make_qq(root)
    raw = json.loads(config_path.read_text(encoding='utf-8'))
    raw['ntqq'] = {'enabled': True, 'db_dir': str(qq), 'qq_number': 10001}
    config_path.write_text(json.dumps(raw), encoding='utf-8')
    config = load_config(config_path, create_dirs=False)
    archive = Archive.open(config.archive_path)
    try:
        archive.upsert_groups([GroupConfig(group_id=100, name='QQ 合成来源')])
    finally:
        archive.close()

    async def run():
        async with archive_session(config_path) as session:
            result = await call(session, 'update_messages', group_id=100,
                                date_from='2026-09-20', date_to='2026-09-23')
            assert result['status'] == 'success' and result['inserted'] == 1
            assert result['source_kind'] == 'qq_local'
            found = await call(session, 'search_messages', query='hello', group_id=100)
            assert found['total'] == 1

    asyncio.run(run())


def test_download_saves_verified_forwarded_attachment_without_overwriting(config_path):
    root = config_path.parent
    destination = root / 'downloaded'
    destination.mkdir()
    existing = destination / '报名表.pdf'
    existing.write_bytes(b'older download')
    source = root / 'originals' / 'local.pdf'
    source.parent.mkdir()
    source.write_bytes(b'synthetic attachment')
    image = source.parent / 'sample.bin'
    Image.new('RGB', (2, 2), (1, 2, 3)).save(image, format='PNG')
    outside = root / 'outside.pdf'
    outside.write_bytes(b'synthetic outside file')
    moment = datetime(2026, 12, 20, 1, tzinfo=timezone.utc)
    payload = {'messages': [{'sender_name': '原作者', 'attachments': [{
        'kind': 'file', 'name': r'..\..\报名表.pdf', 'path': str(source),
        'md5': hashlib.md5(source.read_bytes()).hexdigest(),
    }]}]}
    inner = make_varint_field(45002, 6) + make_bytes_field(48271, json.dumps(payload).encode())
    forwarded = forward_records(make_bytes_field(40800, inner))
    archive = Archive.open(root / 'archive' / 'archive.sqlite')
    try:
        archive.ingest([
            NormalizedMessage(group_id=7, msg_id='downloadable', timestamp=moment, collected_at=moment,
                              message_type='forward', text='转发记录', content_json={'forward_messages': forwarded}),
            NormalizedMessage(group_id=7, msg_id='picture', timestamp=moment, collected_at=moment,
                              message_type='file', content_json={'attachments': [{
                                  'kind': 'image', 'name': '样图', 'path': str(image),
                                  'md5': hashlib.md5(image.read_bytes()).hexdigest(),
                              }]}),
            NormalizedMessage(group_id=7, msg_id='outside', timestamp=moment, collected_at=moment,
                              message_type='file', content_json={'attachments': [{
                                  'kind': 'file', 'name': 'outside.pdf', 'path': str(outside),
                                  'md5': hashlib.md5(outside.read_bytes()).hexdigest(),
                              }]}),
        ])
    finally:
        archive.close()

    async def run():
        async with archive_session(config_path, destination) as session:
            shares = await call(session, 'search_shares', group_id=7, kind='file', query='报名表')
            hit = shares['results'][0]
            ref = hit['forwarded'][0]['attachments'][0]
            assert ref['name'] == '报名表.pdf' and 'path' not in ref
            args = {'group_id': 7, 'msg_id': hit['msg_id'], 'attachment_id': ref['attachment_id']}
            saved = await call(session, 'download_attachment', **args)
            saved_path = Path(saved['path'])
            assert saved_path.parent == destination and saved_path != existing
            assert saved_path.read_bytes() == b'synthetic attachment'
            assert existing.read_bytes() == b'older download'
            assert saved['status'] == 'saved'
            source.write_bytes(b'source changed')
            failed = await call(session, 'download_attachment', **args)
            assert failed['status'] == 'unavailable' and 'path' not in failed
            assert sorted(destination.iterdir()) == sorted([existing, saved_path])
            wrong_group = await session.call_tool('download_attachment', {**args, 'group_id': -8})
            assert wrong_group.is_error
            pictures = await call(session, 'search_shares', group_id=7, kind='image')
            pic_id = pictures['results'][0]['attachments'][0]['attachment_id']
            picture = await call(session, 'download_attachment', group_id=7, msg_id='picture',
                                 attachment_id=pic_id)
            assert picture['name'] == '样图.png'
            assert Path(picture['path']).read_bytes() == image.read_bytes()
            external = await call(session, 'search_shares', group_id=7, kind='file', query='outside.pdf')
            forbidden = await call(session, 'download_attachment', group_id=7, msg_id='outside',
                                   attachment_id=external['results'][0]['attachments'][0]['attachment_id'])
            assert forbidden['status'] == 'unavailable' and 'path' not in forbidden

    asyncio.run(run())
