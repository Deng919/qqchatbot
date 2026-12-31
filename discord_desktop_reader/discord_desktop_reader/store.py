from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .models import GroupRecord, MessageRecord, SenderRecord


SCHEMA = """
CREATE TABLE IF NOT EXISTS reader_sources (
  source_id TEXT PRIMARY KEY,
  platform TEXT NOT NULL,
  account_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'unknown',
  checked_at TEXT,
  last_success_at TEXT,
  error_code TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS reader_groups (
  source_id TEXT NOT NULL,
  group_id TEXT NOT NULL,
  name TEXT NOT NULL,
  native_group_id TEXT NOT NULL DEFAULT '',
  metadata_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (source_id, group_id),
  FOREIGN KEY (source_id) REFERENCES reader_sources(source_id)
);
CREATE TABLE IF NOT EXISTS reader_group_enrollments (
  source_id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  group_id TEXT NOT NULL,
  PRIMARY KEY (source_id, account_id, group_id)
);
CREATE TABLE IF NOT EXISTS reader_messages (
  platform TEXT NOT NULL,
  account_id TEXT NOT NULL,
  group_id TEXT NOT NULL,
  group_name TEXT NOT NULL,
  message_id TEXT NOT NULL,
  timestamp TEXT NOT NULL,
  sender_json TEXT NOT NULL,
  message_type TEXT NOT NULL,
  text TEXT NOT NULL,
  attachments_json TEXT NOT NULL,
  raw_json TEXT NOT NULL,
  source_id TEXT NOT NULL,
  collected_at TEXT,
  PRIMARY KEY (platform, account_id, group_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_reader_messages_time
  ON reader_messages(platform, account_id, group_id, timestamp);
CREATE INDEX IF NOT EXISTS idx_reader_source_group_time
  ON reader_messages(source_id, group_id, timestamp);
CREATE TABLE IF NOT EXISTS reader_cursors (
  source_id TEXT NOT NULL,
  group_id TEXT NOT NULL,
  last_timestamp TEXT,
  last_message_id TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (source_id, group_id)
);
CREATE TABLE IF NOT EXISTS reader_sync_runs (
  run_id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id TEXT NOT NULL,
  group_id TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL,
  inserted INTEGER NOT NULL DEFAULT 0,
  skipped INTEGER NOT NULL DEFAULT 0,
  error_code TEXT NOT NULL DEFAULT ''
);
"""


def enrolled_group_ids(db, source_id: str, account_id: str) -> frozenset[str]:
    # Pre-existing archives may be opened read-only before the next schema migration.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='reader_group_enrollments'").fetchone():
        return frozenset()
    rows = db.execute("""SELECT group_id FROM reader_group_enrollments
                         WHERE source_id=? AND account_id=?""", (source_id, account_id))
    return frozenset(row[0] for row in rows)


class MessageStore:
    """A standalone, queryable raw-message store with idempotent ingestion."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=20)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def enroll_group(self, source_id: str, account_id: str, group_id: str) -> bool:
        with self.connection:
            result = self.connection.execute(
                "INSERT OR IGNORE INTO reader_group_enrollments VALUES(?,?,?)",
                (source_id, account_id, group_id),
            )
            return result.rowcount == 1

    def read(self, source_id: str, group_id: str, start: datetime, end: datetime):
        """Iterate saved messages without opening any upstream source."""
        records = self.connection.execute(
            """SELECT * FROM reader_messages WHERE source_id=? AND group_id=?
              AND julianday(timestamp) BETWEEN julianday(?) AND julianday(?)
              ORDER BY julianday(timestamp),message_id""",
            (source_id, group_id, start.isoformat(), end.isoformat()),
        )
        for row in records:
            yield MessageRecord(
                row["platform"], row["account_id"], row["group_id"], row["group_name"], row["message_id"],
                datetime.fromisoformat(row["timestamp"]), SenderRecord(**json.loads(row["sender_json"])),
                row["message_type"], row["text"], tuple(json.loads(row["attachments_json"])),
                json.loads(row["raw_json"]), row["source_id"],
                datetime.fromisoformat(row["collected_at"]) if row["collected_at"] else None,
            )

    def register_source(self, source, health) -> None:
        self.connection.execute(
            """INSERT INTO reader_sources(source_id,platform,account_id,state,checked_at,last_success_at,error_code)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(source_id) DO UPDATE SET platform=excluded.platform,
               account_id=excluded.account_id,state=excluded.state,checked_at=excluded.checked_at,
               last_success_at=COALESCE(excluded.last_success_at,reader_sources.last_success_at),
               error_code=excluded.error_code""",
            (source.source_id, source.platform, source.account_id, health.state,
             health.checked_at.isoformat(), health.last_success_at.isoformat() if health.last_success_at else None,
             health.error_code),
        )
        self.connection.commit()

    def start_run(self, source_id: str, group_id: str, started_at: datetime | None = None) -> int:
        started_at = started_at or datetime.now(timezone.utc)
        cursor = self.connection.execute(
            "INSERT INTO reader_sync_runs(source_id,group_id,started_at,status) VALUES(?,?,?,?)",
            (source_id, group_id, started_at.isoformat(), "running"),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def finish_run(self, run_id: int, *, status: str, inserted: int = 0, skipped: int = 0,
                   error_code: str = "", finished_at: datetime | None = None) -> None:
        finished_at = finished_at or datetime.now(timezone.utc)
        self.connection.execute(
            "UPDATE reader_sync_runs SET finished_at=?,status=?,inserted=?,skipped=?,error_code=? WHERE run_id=?",
            (finished_at.isoformat(), status, inserted, skipped, error_code, run_id),
        )
        self.connection.commit()

    def upsert_groups(self, source_id: str, groups: Iterable[GroupRecord]) -> None:
        self.connection.executemany(
            """INSERT INTO reader_groups(source_id,group_id,name,native_group_id,metadata_json)
               VALUES(?,?,?,?,?) ON CONFLICT(source_id,group_id) DO UPDATE SET
               name=CASE WHEN excluded.name='channel-' || substr(excluded.group_id,-6)
                         THEN reader_groups.name ELSE excluded.name END,
               native_group_id=excluded.native_group_id,
               metadata_json=json_patch(reader_groups.metadata_json,excluded.metadata_json)""",
            [
                (source_id, group.group_id, group.name, group.native_group_id,
                 json.dumps({
                     key: value for key, value in group.metadata.items()
                     if key not in ("parent_id", "channel_type") or value not in (None, "")
                 }, ensure_ascii=False))
                for group in groups
            ],
        )
        self.connection.commit()

    def cursor(self, source_id: str, group_id: str) -> tuple[datetime | None, str]:
        row = self.connection.execute(
            "SELECT last_timestamp,last_message_id FROM reader_cursors WHERE source_id=? AND group_id=?",
            (source_id, group_id),
        ).fetchone()
        if not row or not row[0]:
            return None, ""
        return datetime.fromisoformat(row[0]), row[1]

    def ingest(self, messages: Iterable[MessageRecord], *,
               fill_attachments: bool = False) -> tuple[int, int, MessageRecord | None]:
        inserted = skipped = 0
        latest: MessageRecord | None = None
        with self.connection:
            for message in messages:
                if latest is None or (message.timestamp, message.message_id) > (latest.timestamp, latest.message_id):
                    latest = message
                row = message.to_dict()
                result = self.connection.execute(
                    """INSERT OR IGNORE INTO reader_messages(
                    platform,account_id,group_id,group_name,message_id,timestamp,sender_json,
                    message_type,text,attachments_json,raw_json,source_id,collected_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (message.platform, message.account_id, message.group_id, message.group_name,
                     message.message_id, row["timestamp"], json.dumps(row["sender"], ensure_ascii=False),
                     message.message_type, message.text, json.dumps(row["attachments"], ensure_ascii=False),
                     json.dumps(message.raw, ensure_ascii=False), message.source_id,
                     row["collected_at"]),
                )
                if result.rowcount:
                    inserted += 1
                else:
                    skipped += 1
                    if fill_attachments and message.attachments:
                        self.connection.execute(
                            """UPDATE reader_messages SET attachments_json=?
                               WHERE platform=? AND account_id=? AND group_id=? AND message_id=?
                                 AND attachments_json='[]'""",
                            (json.dumps(row["attachments"], ensure_ascii=False), message.platform,
                             message.account_id, message.group_id, message.message_id),
                        )
        return inserted, skipped, latest

    def set_cursor(self, source_id: str, group_id: str, message: MessageRecord | None) -> None:
        if message is None:
            return
        self.connection.execute(
            """INSERT INTO reader_cursors(source_id,group_id,last_timestamp,last_message_id)
               VALUES(?,?,?,?) ON CONFLICT(source_id,group_id) DO UPDATE SET
               last_timestamp=excluded.last_timestamp,last_message_id=excluded.last_message_id
               WHERE julianday(excluded.last_timestamp) > julianday(reader_cursors.last_timestamp)
                  OR (excluded.last_timestamp=reader_cursors.last_timestamp
                      AND excluded.last_message_id>reader_cursors.last_message_id)""",
            (source_id, group_id, message.timestamp.isoformat(), message.message_id),
        )
        self.connection.commit()
