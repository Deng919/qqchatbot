from datetime import datetime, timezone
import gzip
import json

from discord_desktop_reader import MessageStore, ReaderService
from discord_desktop_reader import DiscordDesktopReader, DiscordDesktopSourceConfig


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
