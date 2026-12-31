import asyncio
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from io import BytesIO
import gzip
import json

from discord_desktop_reader import MessageStore, ReaderService
from discord_desktop_reader import DiscordDesktopReader, DiscordDesktopSourceConfig
from discord_desktop_reader import discord_desktop
from discord_desktop_reader.mcp import create_server
from discord_desktop_reader.models import GroupRecord


GUILD = "123456789012345"
CHANNEL = "123456789012346"
THREAD = "123456789012347"
AUTHOR = "123456789012348"
STARTER = "123456789012349"
REPLY = "123456789012350"


def write_cache(root, payloads, *, route=True):
    cache = root / "Cache" / "Cache_Data"
    cache.mkdir(parents=True)
    body = " ".join(json.dumps(item, ensure_ascii=False) for item in payloads).encode()
    prefix = f"https://discord.com/channels/{GUILD}/{CHANNEL}".encode() if route else b""
    (cache / "f_messages").write_bytes(prefix + body)


def source(root, tmp_path, **kwargs):
    return DiscordDesktopReader(DiscordDesktopSourceConfig(
        source_id="discord-desktop", account_id="desktop", desktop_path=root,
        attachment_cache_dir=tmp_path / "attachments", **kwargs,
    ))


def test_incomplete_cache_preserves_known_forum_thread_metadata(tmp_path):
    original = GroupRecord("discord", "desktop", THREAD, "缓存读取", THREAD,
                           metadata={"guild_id": GUILD, "parent_id": CHANNEL, "channel_type": 11})
    incomplete = replace(original, name=f"channel-{THREAD[-6:]}",
                         metadata={"guild_id": GUILD, "parent_id": "", "channel_type": None})
    with closing(MessageStore(tmp_path / "reader.sqlite")) as store:
        for group in (original, incomplete):
            store.upsert_groups("discord-desktop", [group])
        name, metadata = store.connection.execute(
            "SELECT name,metadata_json FROM reader_groups WHERE group_id=?", (THREAD,)
        ).fetchone()
    assert name == original.name
    assert json.loads(metadata) == original.metadata


def test_local_desktop_reader_discovers_forum_thread_and_reply(tmp_path):
    root = tmp_path / "discord"
    write_cache(root, [
        {"id": CHANNEL, "type": 15, "name": "问题讨论", "guild_id": GUILD},
        {"id": THREAD, "type": 11, "name": "缓存读取", "guild_id": GUILD,
         "parent_id": CHANNEL},
        {"id": STARTER, "channel_id": THREAD, "guild_id": GUILD,
         "timestamp": "2026-12-01T10:00:00Z", "content": "帖子正文",
         "author": {"id": AUTHOR, "username": "alice", "global_name": "Alice"}},
        {"id": REPLY, "channel_id": THREAD, "guild_id": GUILD,
         "timestamp": "2026-12-01T10:05:00Z", "content": "回复内容",
         "author": {"id": AUTHOR, "username": "alice"},
         "message_reference": {"channel_id": THREAD, "message_id": STARTER}},
    ])
    reader = source(root, tmp_path)
    groups = reader.discover_groups()
    assert any(group.group_id == THREAD for group in groups)
    rows = list(reader.read_messages(THREAD, datetime(2026, 1, 1, tzinfo=timezone.utc),
                                     datetime(2027, 1, 1, tzinfo=timezone.utc)))
    assert [row.message_id for row in rows] == [STARTER, REPLY]
    assert rows[1].message_type == "reply"
    assert rows[0].sender.display_name == "Alice"


def test_local_reader_accepts_chromium_simple_cache_and_gzip_json(tmp_path):
    root = tmp_path / "discord"
    cache = root / "Cache" / "Cache_Data"
    cache.mkdir(parents=True)
    payload = json.dumps({
        "id": STARTER, "channel_id": CHANNEL, "guild_id": GUILD,
        "timestamp": "2026-12-01T10:00:00Z", "content": "压缩缓存",
        "author": {"id": AUTHOR, "username": "alice"},
    }).encode()
    compressed = gzip.compress(payload)
    key = f"https://discord.com/channels/{GUILD}/{CHANNEL}".encode()
    header = (0xFCFB6D1BA7725C30).to_bytes(8, "little") + b"\0\0\0\0" + len(key).to_bytes(4, "little") + b"\0" * 8
    (cache / "simple").write_bytes(header + key + compressed)
    reader = source(root, tmp_path)
    rows = list(reader.read_messages(CHANNEL, datetime(2026, 1, 1, tzinfo=timezone.utc),
                                     datetime(2027, 1, 1, tzinfo=timezone.utc)))
    assert len(rows) == 1 and rows[0].text == "压缩缓存"


def test_local_reader_preserves_attachment_metadata_and_cached_file(tmp_path):
    root = tmp_path / "discord"
    file_bytes = b"local attachment"
    cache = root / "Cache" / "Cache_Data"
    cache.mkdir(parents=True)
    url = "https://cdn.discordapp.com/attachments/123/456/note.txt"
    payload = {
        "id": STARTER, "channel_id": CHANNEL, "guild_id": GUILD,
        "timestamp": "2026-12-01T10:00:00Z", "content": "附件",
        "author": {"id": AUTHOR, "username": "alice"},
        "attachments": [{"id": "456", "filename": "note.txt", "size": len(file_bytes),
                          "content_type": "text/plain", "url": url}],
    }
    message_path = cache / "message"
    message_path.write_bytes(f"https://discord.com/channels/{GUILD}/{CHANNEL}".encode() + url.encode() + json.dumps(payload).encode())
    key = url.encode()
    header = (0xFCFB6D1BA7725C30).to_bytes(8, "little") + b"\0\0\0\0" + len(key).to_bytes(4, "little") + b"\0" * 8
    (cache / "attachment").write_bytes(header + key + file_bytes)
    reader = source(root, tmp_path)
    rows = list(reader.read_messages(CHANNEL, datetime(2026, 1, 1, tzinfo=timezone.utc),
                                     datetime(2027, 1, 1, tzinfo=timezone.utc)))
    assert rows[0].attachments[0]["key"] == "discord:456"
    assert reader.load_attachment(rows[0]).read_bytes() == file_bytes


def test_cached_preview_is_kept_when_the_original_url_is_unavailable(tmp_path):
    from PIL import Image

    root = tmp_path / "discord"
    root.mkdir()
    reader = source(root, tmp_path)
    body = BytesIO()
    Image.new("RGB", (20, 30), "red").save(body, "WEBP")
    payload = body.getvalue()
    preview = tmp_path / "cached-preview"
    preview.write_bytes(payload)
    reader._attachment_files["https://media.discordapp.net/attachments/123/456/note.png?format=webp"] = (preview, 0)
    ref = {"id": "456", "kind": "image", "name": "note.png", "size": len(payload) + 10,
           "url": "https://cdn.discordapp.com/attachments/123/456/note.png"}
    saved = reader.materialize_attachment(ref)
    assert saved.suffix == ".webp"
    assert saved.read_bytes() == payload
    assert reader.attachments.inspect(ref).status == "usable_copy"


def test_local_reader_sync_is_idempotent_and_uses_existing_cursor(tmp_path):
    root = tmp_path / "discord"
    write_cache(root, [{
        "id": STARTER, "channel_id": CHANNEL, "guild_id": GUILD,
        "timestamp": "2026-12-01T10:00:00Z", "content": "本地消息",
        "author": {"id": AUTHOR, "username": "alice"},
    }])
    reader = source(root, tmp_path)
    store = MessageStore(tmp_path / "reader.sqlite")
    service = ReaderService([reader], store)
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    try:
        first = service.sync("discord-desktop", CHANNEL, window_days=30, now=now)
        second = service.sync("discord-desktop", CHANNEL, window_days=30, now=now)
        assert (first["inserted"], first["skipped"]) == (1, 0)
        assert (second["inserted"], second["skipped"]) == (0, 1)
        assert store.cursor("discord-desktop", CHANNEL)[1] == STARTER
    finally:
        store.close()


def test_automatic_sync_keeps_deleted_post_replies_and_attachment(tmp_path, monkeypatch):
    root = tmp_path / "discord"
    content = b"complete original file"
    stale_url = "https://cdn.discordapp.com/attachments/123/456/note.txt?hm=old"
    refreshed_url = stale_url.replace("hm=old", "hm=new")
    entries = {
        f"1/0/https://discord.com/api/v9/channels/{THREAD}/messages": json.dumps([
            {"id": STARTER, "channel_id": THREAD, "guild_id": GUILD,
             "timestamp": "2026-12-01T10:00:00Z", "content": "帖子正文",
             "attachments": [{"id": "456", "filename": "note.txt", "size": len(content), "url": stale_url}]},
            {"id": REPLY, "channel_id": THREAD, "guild_id": GUILD,
             "timestamp": "2026-12-01T10:05:00Z", "content": "回复内容",
             "message_reference": {"channel_id": THREAD, "message_id": STARTER}},
        ]).encode(),
        f"1/0/{refreshed_url}": content,
    }

    class BlockCache:
        def __init__(self, _path):
            pass

        def keys(self):
            return entries.keys()

        def get_cachefile(self, key):
            return [entries[key]]

        def close(self):
            pass

    monkeypatch.setattr(discord_desktop, "ChromiumBlockFileCache", BlockCache)
    cache = root / "Cache" / "Cache_Data"
    cache.mkdir(parents=True)
    (cache / "index").touch()
    (cache / "data_0").touch()
    attachment_dir = tmp_path / "attachments"
    snapshots = tmp_path / "snapshots"
    reader = source(root, tmp_path, snapshot_cache_dir=snapshots)
    store = MessageStore(tmp_path / "reader.sqlite")
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    try:
        assert ReaderService([reader], store).sync_all(now=now)[0]["inserted"] == 2
        entries.clear()
        (cache / "index").unlink()
        (cache / "data_0").unlink()
        fresh_reader = source(root, tmp_path, snapshot_cache_dir=snapshots)
        assert ReaderService([fresh_reader], store).sync_all(now=now) == []
    finally:
        store.close()

    server = create_server({"store_path": str(tmp_path / "reader.sqlite"),
                            "download_dir": str(tmp_path / "downloads"),
                            "sources": [{"kind": "discord", "desktop_path": str(root),
                                         "attachment_cache_dir": str(attachment_dir)}]})

    async def read_deleted_post():
        location = {"source_id": "discord-desktop", "group_id": THREAD, "msg_id": STARTER}
        context = await server.call_tool("get_message_context", location)
        rows = context.structured_content["messages"]
        assert [row["text"] for row in rows] == ["帖子正文", "回复内容"]
        download = await server.call_tool("download_attachment", {
            **location, "attachment_id": rows[0]["attachments"][0]["attachment_id"],
        })
        assert download.structured_content["status"] == "saved"

    asyncio.run(read_deleted_post())
    assert (tmp_path / "downloads" / "note.txt").read_bytes() == content
