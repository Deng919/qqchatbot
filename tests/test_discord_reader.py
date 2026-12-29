from datetime import datetime, timezone
import json

import httpx

from qq_wechat_reader import MessageStore, ReaderService
from qq_wechat_reader.adapters import DiscordReader, DiscordSourceConfig


def make_client():
    channels = [
        {"id": "10", "type": 15, "name": "问题讨论"},
        {"id": "11", "type": 0, "name": "公告"},
    ]
    active = [{"id": "200", "type": 11, "parent_id": "10", "name": "如何配置读取器"}]
    starter = {
        "id": "201", "channel_id": "200", "timestamp": "2026-12-01T10:00:00+00:00",
        "content": "论坛帖正文", "author": {"id": "u1", "username": "alice", "global_name": "Alice"},
        "attachments": [{"id": "a1", "filename": "note.txt", "size": 3,
                         "content_type": "text/plain", "url": "https://cdn.discord.test/a1"}],
    }
    reply = {
        "id": "202", "channel_id": "200", "timestamp": "2026-12-01T10:05:00+00:00",
        "content": "补充回复", "author": {"id": "u2", "username": "bob"},
        "message_reference": {"channel_id": "200", "message_id": "201"}, "attachments": [],
    }

    def handler(request: httpx.Request):
        path = request.url.path
        if path == "/api/v10/guilds/g1":
            return httpx.Response(200, json={"id": "g1", "name": "测试服务器"})
        if path == "/api/v10/guilds/g1/channels":
            return httpx.Response(200, json=channels)
        if path == "/api/v10/guilds/g1/threads/active":
            return httpx.Response(200, json={"threads": active, "members": []})
        if path.endswith("/threads/archived/public"):
            return httpx.Response(200, json={"threads": [], "members": [], "has_more": False})
        if path == "/api/v10/channels/200/messages":
            if request.url.params.get("before"):
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[reply, starter])
        if path == "/a1":
            return httpx.Response(200, content=b"abc")
        return httpx.Response(404, json={"message": "not found"})

    return httpx.Client(transport=httpx.MockTransport(handler)), starter, reply


def test_discord_reader_discovers_forum_posts_and_replies(tmp_path):
    client, starter, reply = make_client()
    reader = DiscordReader(DiscordSourceConfig(
        source_id="discord:g1", account_id="bot", guild_id="g1", token="synthetic",
        api_base="https://discord.test/api/v10", attachment_cache_dir=tmp_path / "cache",
    ), client=client)
    try:
        groups = reader.discover_groups()
        post = next(item for item in groups if item.group_id == "200")
        assert post.name == "#问题讨论 / 如何配置读取器"
        rows = list(reader.read_messages("200", datetime(2026, 1, 1, tzinfo=timezone.utc),
                                         datetime(2027, 1, 1, tzinfo=timezone.utc)))
        assert [item.message_id for item in rows] == ["202", "201"]
        assert rows[0].message_type == "reply"
        assert rows[1].message_type == "text"
        assert rows[1].sender.display_name == "Alice"
        assert rows[1].attachments[0]["key"] == "discord:a1"
        assert reader.load_attachment(rows[1]).read_bytes() == b"abc"
    finally:
        reader.close()


def test_discord_reader_sync_is_idempotent_and_uses_cursor(tmp_path):
    client, _, _ = make_client()
    reader = DiscordReader(DiscordSourceConfig(
        source_id="discord:g1", account_id="bot", guild_id="g1", token="synthetic",
        api_base="https://discord.test/api/v10",
    ), client=client)
    store = MessageStore(tmp_path / "reader.sqlite")
    service = ReaderService([reader], store)
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    try:
        first = service.sync("discord:g1", "200", window_days=30, now=now)
        second = service.sync("discord:g1", "200", window_days=30, now=now)
        assert (first["inserted"], first["skipped"]) == (2, 0)
        assert (second["inserted"], second["skipped"]) == (0, 2)
        assert store.cursor("discord:g1", "200")[1] == "202"
        assert store.connection.execute("SELECT COUNT(*) FROM reader_messages").fetchone()[0] == 2
    finally:
        reader.close()
        store.close()


def test_discord_reader_reports_missing_token_as_unavailable(tmp_path):
    reader = DiscordReader(DiscordSourceConfig(
        source_id="discord:g1", account_id="bot", guild_id="g1", token="",
        api_base="https://discord.test/api/v10",
    ))
    try:
        health = reader.health()
        assert health.state == "unavailable"
        assert health.error_code == "source_unavailable"
    finally:
        reader.close()
