"""One-time copy from a QQ Digest group archive to the independent reader."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qq_wechat_reader.cli import load_settings, open_service
from qq_wechat_reader.models import GroupRecord, MessageRecord, SenderRecord, SourceHealth


def copy_history(old_path, settings):
    legacy = old_path.resolve()
    if Path(settings["store_path"]).resolve() == legacy:
        raise ValueError("Use a different database for the independent archive")
    qq = [item for item in settings["sources"] if item["kind"] == "qq"]
    if len(qq) > 1:
        raise ValueError("The old QQ history requires a single explicit QQ source")
    by_group = {str(item["group_id"]): item for item in settings["sources"] if item["kind"] == "wechat"}
    copied = {"groups": 0, "inserted": 0, "skipped": 0, "unmapped_groups": 0}
    now = datetime.now(timezone.utc)
    with closing(sqlite3.connect(legacy.as_uri() + "?mode=ro", uri=True)) as old, open_service(settings) as service:
        old.row_factory = sqlite3.Row
        old.execute("PRAGMA query_only=ON")
        old.execute("BEGIN")
        for group in old.execute("SELECT group_id,name FROM groups ORDER BY group_id"):
            gid = str(group["group_id"])
            item = by_group.get(gid) if gid.startswith("-") else next(iter(qq), None)
            if item is None:
                copied["unmapped_groups"] += 1
                continue
            source = service.sources[item.get("source_id", f"qq:{item['account_id']}")]
            store = service.store
            store.register_source(source, SourceHealth(source.source_id, source.platform, "unknown", now))
            store.upsert_groups(source.source_id, [GroupRecord(source.platform, source.account_id, gid, group["name"])])
            cursor = old.execute("SELECT * FROM messages WHERE group_id=? ORDER BY timestamp,msg_id", (group["group_id"],))
            while rows := cursor.fetchmany(1000):
                def record(row):
                    metadata = json.loads(row["content_json"])
                    card = str(metadata.get("sender_card") or "")
                    nickname = str(metadata.get("sender_nickname") or "")
                    remark = str(metadata.get("sender_remark") or "")
                    wechat = metadata.get("wechat") or {}
                    sender_id = str(metadata.get("sender_uid") or wechat.get("sender_id") or row["sender_qq"] or "")
                    display = card or str(metadata.get("sender_name") or "") or nickname or remark or sender_id
                    return MessageRecord(
                        source.platform, source.account_id, gid, group["name"], row["msg_id"],
                        datetime.fromisoformat(row["timestamp"]),
                        SenderRecord(source.platform, sender_id, row["sender_qq"], nickname, card, remark, display),
                        row["message_type"], row["text"],
                        tuple(metadata.get("attachments") or ()),
                        {"content_json": metadata, "legacy_source_id": row["source_id"]},
                        source.source_id, datetime.fromisoformat(row["collected_at"]),
                    )
                inserted, skipped, _ = store.ingest(record(row) for row in rows)
                copied["inserted"] += inserted
                copied["skipped"] += skipped
            copied["groups"] += 1
    return copied


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-db", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(copy_history(args.legacy_db, load_settings(args.config))))


if __name__ == "__main__":
    main()
