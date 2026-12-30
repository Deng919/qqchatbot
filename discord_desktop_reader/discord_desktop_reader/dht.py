"""Import saved messages from a local Discord History Tracker database."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from .attachments import AttachmentUnavailable
from .discord_desktop import _attachment_ref
from .models import GroupRecord, MessageRecord, SenderRecord


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ATTACHMENT_COLUMNS = "a.attachment_id, a.name, a.type, a.normalized_url, a.download_url, a.size"


def _reference(row, message_id: str = "") -> dict:
    return _attachment_ref({"id": str(row["attachment_id"]), "filename": row["name"],
                            "content_type": row["type"], "url": row["download_url"] or row["normalized_url"],
                            "size": row["size"]}, message_id)


def _scope(group_id, guild_id, include_dms):
    return ("""(? IS NULL OR CAST(c.id AS TEXT)=?) AND
               ((s.type='SERVER' AND (?='' OR CAST(c.server AS TEXT)=?))
                OR (? AND s.type IN ('DM', 'GROUP')))""",
            (group_id, group_id, guild_id, guild_id, include_dms))


def import_dht(path: Path, source, store, group_id: str | None = None) -> dict:
    result = {"source_id": source.source_id, "input": "dht", "status": "success",
              "groups": 0, "inserted": 0, "saved_attachments": 0}
    if group_id is not None:
        result["group_id"] = group_id
    db = store.connection
    db.execute("ATTACH DATABASE ? AS dht", (path.resolve().as_uri() + "?mode=ro",))
    try:
        version = db.execute("SELECT value FROM dht.metadata WHERE key='version'").fetchone()
        if version is None or str(version[0]) != "11":
            raise sqlite3.DatabaseError("Unsupported Discord History Tracker schema")
        where, params = _scope(group_id, source.source.guild_id, source.source.include_dms)
        groups = {}
        rows = db.execute(f"""SELECT c.id, c.name, c.parent_id, p.name AS parent_name, c.server, s.type
                              FROM dht.channels c JOIN dht.servers s ON s.id=c.server
                              JOIN (SELECT DISTINCT channel_id FROM dht.messages) m ON m.channel_id=c.id
                              LEFT JOIN dht.channels p ON p.id=c.parent_id WHERE {where}""", params)
        for row in rows:
            channel = str(row["id"])
            name = f"#{row['parent_name']} / {row['name']}" if row["parent_name"] else row["name"]
            groups[channel] = GroupRecord(source.platform, source.account_id, channel, name, channel, metadata={
                "guild_id": str(row["server"]) if row["type"] == "SERVER" else "@me",
                "parent_id": str(row["parent_id"] or ""), "source": "discord_history_tracker",
            })
        if not groups:
            return result
        result["groups"] = len(groups)
        if db.execute("SELECT 1 FROM reader_sources WHERE source_id=?", (source.source_id,)).fetchone() is None:
            now = datetime.now(timezone.utc)
            db.execute("INSERT OR IGNORE INTO reader_sources(source_id,platform,account_id,state,checked_at,last_success_at) VALUES(?,?,?,?,?,?)",
                       (source.source_id, source.platform, source.account_id, "ok", now.isoformat(), now.isoformat()))
        store.upsert_groups(source.source_id, groups.values())

        collected_at = datetime.now(timezone.utc)
        last_id = 0
        while rows := db.execute(f"""SELECT m.*, u.name, u.display_name, r.replied_to_id, e.edit_timestamp
                 FROM dht.messages m JOIN dht.channels c ON c.id=m.channel_id
                 JOIN dht.servers s ON s.id=c.server LEFT JOIN dht.users u ON u.id=m.sender_id
                 LEFT JOIN dht.message_replied_to r ON r.message_id=m.message_id
                 LEFT JOIN dht.message_edit_timestamps e ON e.message_id=m.message_id
                 WHERE m.message_id>? AND {where} AND NOT EXISTS (SELECT 1 FROM reader_messages a
                     WHERE a.platform=? AND a.account_id=? AND a.group_id=CAST(m.channel_id AS TEXT)
                       AND a.message_id=CAST(m.message_id AS TEXT))
                 ORDER BY m.message_id LIMIT 500""", (last_id, *params, source.platform, source.account_id)).fetchall():
            messages = []
            for row in rows:
                channel = groups.get(str(row["channel_id"]))
                if channel is None:
                    continue  # DHT discovered a new channel during the import.
                message_id = str(row["message_id"])
                sender_id = str(row["sender_id"])
                reply_to = str(row["replied_to_id"] or "")
                attachments = db.execute(f"""SELECT {ATTACHMENT_COLUMNS} FROM dht.attachments a
                      JOIN dht.message_attachments ma ON ma.attachment_id=a.attachment_id
                      WHERE ma.message_id=? ORDER BY a.attachment_id""", (row["message_id"],))
                message_type = "text"
                if reply_to:
                    message_type = "reply"
                elif message_id == channel.group_id and channel.metadata["parent_id"]:
                    message_type = "thread_starter"
                messages.append(MessageRecord(
                    source.platform, source.account_id, channel.group_id, channel.name, message_id,
                    EPOCH + timedelta(milliseconds=row["timestamp"]),
                    SenderRecord(source.platform, sender_id, row["display_name"] or row["name"] or sender_id),
                    message_type, row["text"], tuple(_reference(a, message_id) for a in attachments),
                    {"source": "discord_history_tracker", "reply_to_message_id": reply_to,
                     "edit_timestamp_ms": row["edit_timestamp"]}, source.source_id, collected_at,
                ))
            inserted, _, _ = store.ingest(messages)
            result["inserted"] += inserted
            last_id = rows[-1]["message_id"]

        if source.attachments.cache_dir is not None:
            result["saved_attachments"] = _archive_downloads(db, path, source, where, params)
        return result
    finally:
        db.execute("DETACH DATABASE dht")


def _archive_downloads(db, path, source, where, params) -> int:
    sidecar = path.with_name(path.name + "_downloads")
    separate_downloads = sidecar.is_file()
    if separate_downloads:
        db.execute("ATTACH DATABASE ? AS dht_downloads", (sidecar.resolve().as_uri() + "?mode=ro",))
    schema = "dht_downloads" if separate_downloads else "dht"
    try:
        table = db.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name='download_blobs'").fetchone()
        if table is None:
            return 0
        rows = db.execute(f"""SELECT DISTINCT {ATTACHMENT_COLUMNS} FROM dht.attachments a
            JOIN dht.message_attachments ma ON ma.attachment_id=a.attachment_id
            JOIN dht.messages m ON m.message_id=ma.message_id JOIN dht.channels c ON c.id=m.channel_id
            JOIN dht.servers s ON s.id=c.server JOIN {schema}.download_blobs b ON b.normalized_url=a.normalized_url
            WHERE {where} AND length(b.blob)=a.size AND a.size<=?""", (*params, source.source.max_file_bytes)).fetchall()
        saved = 0
        for row in rows:
            reference = _reference(row)
            if source.attachments.archived_path(reference) is not None:
                continue
            blob = db.execute(f"SELECT blob FROM {schema}.download_blobs WHERE normalized_url=? AND length(blob)=?",
                              (row["normalized_url"], row["size"])).fetchone()
            if blob is not None:
                try:
                    source.attachments.materialize(reference, body=blob[0])
                    saved += 1
                except (AttachmentUnavailable, OSError):
                    continue
        return saved
    finally:
        if schema == "dht_downloads":
            db.execute("DETACH DATABASE dht_downloads")
