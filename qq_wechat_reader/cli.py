from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from datetime import datetime, timezone
from pathlib import Path

from .adapters import DiscordDesktopReader, DiscordDesktopSourceConfig, QQReader, WeChatSourceConfig
from .wechat_reader import WeChatReader
from .service import ReaderService
from .store import MessageStore


def load_settings(config_path: Path):
    return json.loads(config_path.read_text(encoding="utf-8-sig"))


def make_service(config, *, writable=True):
    sources = []
    scope = {}
    for item in config.get("sources", []):
        kind = item["kind"]
        if kind == "qq":
            sources.append(QQReader(item["db_dir"], item["account_id"], item.get("timezone", "Asia/Shanghai")))
        elif kind == "wechat":
            sources.append(WeChatReader(WeChatSourceConfig(
                source_id=item["source_id"], account_id=str(item["account_id"]),
                group_id=str(item["group_id"]), native_group_id=str(item["native_group_id"]),
                group_name=str(item["group_name"]), archive_path=Path(item["archive_path"]),
                expected_binding=item.get("expected_binding"),
                account_dir=Path(item["account_dir"]) if item.get("account_dir") else None,
                attachment_cache_dir=Path(item["attachment_cache_dir"]) if item.get("attachment_cache_dir") else None,
                wxid=str(item.get("wxid") or ""), image_key=item.get("image_key"),
                xor_key=item.get("xor_key"), cfg_dword=item.get("cfg_dword"))))
        elif kind == "discord":
            sources.append(DiscordDesktopReader(DiscordDesktopSourceConfig(
                source_id=str(item.get("source_id") or "discord-desktop"),
                account_id=str(item.get("account_id") or "desktop"),
                desktop_path=Path(item["desktop_path"]) if item.get("desktop_path") else None,
                guild_id=str(item.get("guild_id") or ""),
                max_file_bytes=int(item.get("max_file_bytes", 64 * 1024 * 1024)),
                full_cache=bool(item.get("full_cache", False)),
                include_dms=bool(item.get("include_dms", True)),
                attachment_cache_dir=Path(item["attachment_cache_dir"]) if item.get("attachment_cache_dir") else None,
                snapshot_cache_dir=Path(item["snapshot_cache_dir"]) if item.get("snapshot_cache_dir") else None,
                parse_block_cache=bool(item.get("parse_block_cache", True)),
            )))
        else:
            raise ValueError(f"unsupported source kind: {kind}")
        source = sources[-1]
        if kind == "qq" and item.get("source_id"):
            source.source_id = str(item["source_id"])
        if "group_ids" in item:
            scope[source.source_id] = frozenset(map(str, item["group_ids"]))
    store_path = config.get("store_path")
    return ReaderService(sources, MessageStore(store_path) if writable and store_path else None, scope)


@contextmanager
def open_service(config):
    service = make_service(config)
    try:
        yield service
    finally:
        for source in service.sources.values():
            close = getattr(source, "close", None)
            if callable(close):
                close()
        if service.store:
            service.store.close()


def _parse_datetime(value: str) -> datetime:
    """Parse an ISO-8601 timestamp and make a missing timezone explicit."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Standalone QQ and WeChat message reader")
    parser.add_argument("--config", type=Path, required=True, help="JSON reader configuration")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("discover")
    sub.add_parser("health")
    read = sub.add_parser("read", help="Read raw messages as one JSON object per line")
    read.add_argument("--source-id", required=True)
    read.add_argument("--group-id", required=True)
    read.add_argument("--start", required=True, help="ISO-8601 start timestamp")
    read.add_argument("--end", required=True, help="ISO-8601 end timestamp")
    read.add_argument("--archived", action="store_true", help="Read the independent archive instead of the source")
    sync = sub.add_parser("sync")
    sync.add_argument("--days", type=int, default=30)
    run = sub.add_parser("run", help="在一个进程中持续采集并保存 QQ/微信消息")
    run.add_argument("--days", type=int, default=30)
    run.add_argument("--interval", type=int, default=600, help="两次采集之间的秒数")
    run.add_argument("--once", action="store_true", help="只采集一轮后退出")
    args = parser.parse_args(argv)
    settings = load_settings(args.config)
    if args.command == "run":
        from .worker import run
        runtime_settings = {**settings, "interval_seconds": args.interval, "window_days": args.days}
        run(runtime_settings, once=args.once,
            on_cycle=lambda result: print(json.dumps(result, ensure_ascii=False), flush=True))
        return 0

    service = make_service(settings)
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
        elif args.command == "read":
            if args.archived and service.store is None:
                parser.error("--archived requires store_path")
            reader = service.store.read if args.archived else service.read
            for message in reader(
                args.source_id,
                args.group_id,
                _parse_datetime(args.start),
                _parse_datetime(args.end),
            ):
                print(json.dumps(message.to_dict(), ensure_ascii=False))
        elif args.command == "sync":
            print(json.dumps(service.sync_all(window_days=args.days, now=datetime.now(timezone.utc)), ensure_ascii=False))
        else:
            raise AssertionError("run is handled before opening a service")
    finally:
        for source in service.sources.values():
            close = getattr(source, "close", None)
            if callable(close):
                close()
        if service.store:
            service.store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

