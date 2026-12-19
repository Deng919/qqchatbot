import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys

import pytest

pytest.importorskip('mcp.server.mcpserver')
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from qq_digest.archive import Archive
from qq_digest.archive_mcp import read_archive
from qq_digest.models import GroupConfig, NormalizedMessage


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
                assert {t.name for t in tools} == {'list_groups', 'search_messages', 'get_message_context'}
                assert all(t.annotations.read_only_hint for t in tools)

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
