import asyncio
import sqlite3

from discord_desktop_reader.cli import open_service
from discord_desktop_reader.mcp import create_server


def test_dht_import_adds_older_history_without_a_cache_and_keeps_downloads(tmp_path):
    tracked = tmp_path / "tracked.dht"
    db = sqlite3.connect(tracked)
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO metadata VALUES ('version', '11');
        CREATE TABLE servers (id INTEGER PRIMARY KEY, name TEXT, type TEXT);
        CREATE TABLE channels (id INTEGER PRIMARY KEY, name TEXT, parent_id INTEGER, server INTEGER);
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, display_name TEXT);
        CREATE TABLE messages (message_id INTEGER PRIMARY KEY, sender_id INTEGER, channel_id INTEGER, text TEXT, timestamp INTEGER);
        CREATE TABLE message_replied_to (message_id INTEGER PRIMARY KEY, replied_to_id INTEGER);
        CREATE TABLE message_edit_timestamps (message_id INTEGER PRIMARY KEY, edit_timestamp INTEGER);
        CREATE TABLE attachments (attachment_id INTEGER PRIMARY KEY, name TEXT, type TEXT,
                                  normalized_url TEXT, download_url TEXT, size INTEGER);
        CREATE TABLE message_attachments (message_id INTEGER, attachment_id INTEGER);
        CREATE TABLE download_blobs (normalized_url TEXT PRIMARY KEY, blob BLOB);
        INSERT INTO servers VALUES (100, 'Test Server', 'SERVER'), (200, 'Private chat', 'DM');
        INSERT INTO channels VALUES (10, '讨论', NULL, 100), (11, '帖子标题', 10, 100), (200, 'Private chat', NULL, 200);
        INSERT INTO users VALUES (1, 'alice', '爱丽丝');
        INSERT INTO messages VALUES (20, 1, 11, '回复', 1760000000000), (201, 1, 200, '不在配置范围内', 1760000000000);
        INSERT INTO message_replied_to VALUES (20, 11);
    """)
    settings = {"store_path": str(tmp_path / "reader.sqlite"), "dht_database": str(tracked),
                "download_dir": str(tmp_path / "exports"),
                "sources": [{"kind": "discord", "desktop_path": str(tmp_path / "discord-missing"),
                             "include_dms": False, "guild_id": "100", "attachment_cache_dir": str(tmp_path / "attachments")}]}
    try:
        with open_service(settings) as service:
            assert service.sync_all()[-1]["inserted"] == 1
            assert service.sync_all()[-1]["inserted"] == 0

        db.executescript("""
            INSERT INTO messages VALUES (11, 1, 11, '后来翻到的正文', 1750000000000);
            INSERT INTO attachments VALUES (31, 'example.txt', 'text/plain', 'https://cdn.discordapp.com/attachments/11/31/example.txt', NULL, 4);
            INSERT INTO message_attachments VALUES (11, 31);
        """)
        server = create_server(settings)

        async def update_post():
            result = await server.call_tool("update_messages", {"source_id": "discord-desktop", "group_id": "11"})
            assert result.structured_content["inserted"] == 1
            assert result.structured_content["saved_attachments"] == 0

        asyncio.run(update_post())
        url = db.execute("SELECT normalized_url FROM attachments").fetchone()[0]
        downloads = sqlite3.connect(tracked.with_name(tracked.name + "_downloads"))
        try:
            downloads.execute("CREATE TABLE download_blobs (normalized_url TEXT PRIMARY KEY, blob BLOB)")
            downloads.execute("INSERT INTO download_blobs VALUES (?, ?)", (url, b"file"))
            downloads.commit()
        finally:
            downloads.close()
        with open_service(settings) as service:
            result = service.sync_all()[-1]
            assert (result["inserted"], result["saved_attachments"]) == (0, 1)

        db.execute("DELETE FROM messages")
        db.commit()
        tracked.with_name(tracked.name + "_downloads").unlink()
        with open_service(settings) as service:
            service.sync_all()

        async def read_saved_post():
            search = await server.call_tool("search_messages", {})
            rows = search.structured_content["messages"]
            assert [(r["msg_id"], r["message_type"], r["text"]) for r in rows] == [
                ("20", "reply", "回复"), ("11", "thread_starter", "后来翻到的正文"),
            ]
            assert rows[1]["group_name"] == "#讨论 / 帖子标题"
            assert rows[1]["sender_name"] == "爱丽丝"
            download = await server.call_tool("download_attachment", {
                "source_id": "discord-desktop", "group_id": "11", "msg_id": "11",
                "attachment_id": rows[1]["attachments"][0]["attachment_id"],
            })
            assert download.structured_content["status"] == "saved"

        asyncio.run(read_saved_post())
        assert (tmp_path / "exports" / "example.txt").read_bytes() == b"file"
    finally:
        db.close()
