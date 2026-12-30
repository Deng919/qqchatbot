from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import threading

from .discord_desktop import DiscordDesktopReader, DiscordDesktopSourceConfig
from .service import ReaderService
from .store import MessageStore


def load_settings(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def make_service(settings: dict, *, writable: bool = True) -> ReaderService:
    item = next((value for value in settings.get("sources", []) if value.get("kind") == "discord"), None)
    if item is None:
        raise ValueError("配置中缺少 kind=discord 的来源")
    source = DiscordDesktopReader(DiscordDesktopSourceConfig(
        source_id=str(item.get("source_id") or "discord-desktop"),
        account_id=str(item.get("account_id") or "desktop"),
        desktop_path=Path(item["desktop_path"]) if item.get("desktop_path") else None,
        guild_id=str(item.get("guild_id") or ""),
        max_file_bytes=int(item.get("max_file_bytes", 64 * 1024 * 1024)),
        full_cache=bool(item.get("full_cache", True)),
        include_dms=bool(item.get("include_dms", True)),
        attachment_cache_dir=Path(item["attachment_cache_dir"]) if item.get("attachment_cache_dir") else None,
        snapshot_cache_dir=Path(item["snapshot_cache_dir"]) if item.get("snapshot_cache_dir") else None,
        parse_block_cache=bool(item.get("parse_block_cache", True)),
    ))
    store = MessageStore(settings["store_path"]) if writable and settings.get("store_path") else None
    return ReaderService([source], store)


@contextmanager
def open_service(settings: dict):
    service = make_service(settings)
    try:
        yield service
    finally:
        for source in service.sources.values():
            source.close()
        if service.store:
            service.store.close()


def parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Standalone local Discord Desktop cache reader")
    parser.add_argument("--config", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("discover")
    sub.add_parser("health")
    read = sub.add_parser("read")
    read.add_argument("--source-id", required=True)
    read.add_argument("--group-id", required=True)
    read.add_argument("--start", required=True)
    read.add_argument("--end", required=True)
    sync = sub.add_parser("sync")
    sync.add_argument("--days", type=int, default=30)
    run = sub.add_parser("run")
    run.add_argument("--days", type=int, default=30)
    run.add_argument("--interval", type=int, default=60)
    run.add_argument("--once", action="store_true")
    track = sub.add_parser("track", help="在 Discord 桌面客户端追踪帖子历史")
    track.add_argument("--group-id", help="可选的频道或帖子 ID，用于锁定目标")
    track.add_argument("--guild-id", help="不在归档中的帖子需要同时提供服务器 ID")
    track.add_argument("--restart-discord", action="store_true", help="允许为自动追踪重启正在运行的 Discord")
    track.add_argument("--through-known", action="store_true", help="翻过已归档的消息页继续查找更早的历史")
    track.add_argument("--no-download-attachments", action="store_true", help="归档附件引用，跳过原件下载")
    track.add_argument("--manual", action="store_true", help="只启动接收器，将追踪代码复制到剪贴板")
    track.add_argument("--enable-console", action="store_true", help="启用 Discord 开发者工具的快捷键")
    args = parser.parse_args(argv)
    settings = load_settings(args.config)
    if args.command == "track" and args.group_id and not (args.manual or args.enable_console):
        from .native_tracking import NativeTracking
        capture = NativeTracking(settings, args.group_id, args.guild_id,
                                 restart_discord=args.restart_discord, through_known=args.through_known,
                                 download_attachments=not args.no_download_attachments)
        capture.start()
        try:
            capture.wait()
        except KeyboardInterrupt:
            capture.stop()
        result = capture.status()
        print(json.dumps(result, ensure_ascii=False))
        return 1 if result["status"] == "failed" else 0
    if args.command == "track":
        from .tracker import DesktopTracker, enable_desktop_console
        tracker = DesktopTracker(settings, args.group_id, download_attachments=not args.no_download_attachments)
        try:
            if args.enable_console and enable_desktop_console(tracker.source.desktop_path):
                print("Discord 控制台快捷键已启用，重启 Discord 后生效。", flush=True)
            tracker.start()
            print("追踪脚本已复制。请在 Discord App 打开目标帖子，再将脚本粘贴到控制台并按回车。", flush=True)
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        finally:
            tracker.stop()
        return 0
    if args.command == "run":
        from .worker import run
        return 0 if run({**settings, "window_days": args.days, "interval_seconds": args.interval}, once=args.once) else 0
    with open_service(settings) as service:
        if args.command == "discover":
            print(json.dumps([group.__dict__ for group in service.discover_groups()], ensure_ascii=False, default=str))
        elif args.command == "health":
            print(json.dumps([health.__dict__ for health in service.health()], ensure_ascii=False, default=str))
        elif args.command == "read":
            for message in service.read(args.source_id, args.group_id, parse_datetime(args.start), parse_datetime(args.end)):
                print(json.dumps(message.to_dict(), ensure_ascii=False))
        elif args.command == "sync":
            print(json.dumps(service.sync_all(window_days=args.days), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
