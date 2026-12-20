from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from .adapters import QQReader, WeChatArchiveReader, WeChatSourceConfig
from .service import ReaderService
from .store import MessageStore


def _service(config_path: Path):
    config = json.loads(config_path.read_text(encoding="utf-8"))
    sources = []
    for item in config.get("sources", []):
        kind = item["kind"]
        if kind == "qq":
            sources.append(QQReader(item["db_dir"], item["account_id"], item.get("timezone", "Asia/Shanghai")))
        elif kind == "wechat":
            sources.append(WeChatArchiveReader(WeChatSourceConfig(
                source_id=item["source_id"], account_id=str(item["account_id"]),
                group_id=str(item["group_id"]), native_group_id=str(item["native_group_id"]),
                group_name=str(item["group_name"]), archive_path=Path(item["archive_path"]),
                expected_binding=item.get("expected_binding"))))
        else:
            raise ValueError(f"unsupported source kind: {kind}")
    store_path = config.get("store_path")
    return ReaderService(sources, MessageStore(store_path) if store_path else None)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Standalone QQ and WeChat message reader")
    parser.add_argument("--config", type=Path, required=True, help="JSON reader configuration")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("discover")
    sub.add_parser("health")
    sync = sub.add_parser("sync")
    sync.add_argument("--days", type=int, default=30)
    args = parser.parse_args(argv)
    service = _service(args.config)
    try:
        if args.command == "discover":
            print(json.dumps([{
                **group.__dict__,
                "latest_message_at": group.latest_message_at.isoformat() if group.latest_message_at else None,
            } for group in service.discover_groups()], ensure_ascii=False, default=str))
        elif args.command == "health":
            print(json.dumps([{
                **health.__dict__,
                "checked_at": health.checked_at.isoformat(),
                "last_success_at": health.last_success_at.isoformat() if health.last_success_at else None,
            } for health in service.health()], ensure_ascii=False))
        else:
            print(json.dumps(service.sync_all(window_days=args.days, now=datetime.now(timezone.utc)), ensure_ascii=False))
    finally:
        if service.store:
            service.store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

