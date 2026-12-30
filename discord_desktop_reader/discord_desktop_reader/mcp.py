"""MCP tools for the standalone Discord Desktop archive."""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
import threading
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from anyio import to_thread
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from .cli import load_settings, make_service, open_service
from .tracker import DesktopTracker, enable_desktop_console


READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
LOCAL_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
Identifier = Annotated[str, Field(min_length=1, max_length=512)]
Keyword = Annotated[str, Field(max_length=300)]
Page = Annotated[int, Field(ge=1, le=100)]
PageSize = Annotated[int, Field(ge=1, le=50)]
STAMP = "julianday(timestamp)"


@contextmanager
def open_archive(settings: dict):
    path = Path(settings["store_path"]).resolve()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        yield db
    finally:
        db.close()


def _dates(start: date | None, end: date | None):
    if start and end and start > end:
        raise ValueError("开始日期不能晚于结束日期")
    lower = datetime.combine(start, time.min, timezone.utc) if start else None
    upper = datetime.combine(end, time.max, timezone.utc) if end else None
    return lower, upper


def _links(text: str) -> list[str]:
    values = re.findall(r"https?://[^\s<>()\"'，。！？；、]+", text or "", re.I)
    return list(dict.fromkeys(value.rstrip(".,!?;") for value in values))


def _references(row):
    items = json.loads(row["attachments_json"])
    return [item for item in items if isinstance(item, dict)]


def _attachment_key(ref: dict[str, Any], index: int) -> str:
    payload = json.dumps([ref, index], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _safe_name(value: str) -> str:
    name = PureWindowsPath(str(value or "attachment")).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return (name or "attachment")[:180]


def _sender(row):
    data = json.loads(row["sender_json"])
    return {"sender_id": data.get("sender_id", ""), "sender_name": data.get("display_name", "")}


def _public_message(row) -> dict[str, Any]:
    attachments = []
    for index, ref in enumerate(_references(row)):
        attachments.append({
            "name": str(ref.get("name") or "")[:200],
            "kind": ref.get("kind", "file"),
            "availability": ref.get("availability", "unknown"),
            "attachment_id": _attachment_key(ref, index),
        })
    return {
        "source_id": row["source_id"],
        "group_id": row["group_id"],
        "group_name": row["group_name"],
        "msg_id": row["message_id"],
        "platform": row["platform"],
        "timestamp": row["timestamp"],
        "message_type": row["message_type"],
        "text": row["text"],
        "links": _links(row["text"]),
        "attachments": attachments,
        **_sender(row),
    }


def _message_rows(db, source_id=None, group_id=None, start=None, end=None):
    clauses, params = [], []
    if source_id:
        clauses.append("source_id=?")
        params.append(source_id)
    if group_id:
        clauses.append("group_id=?")
        params.append(group_id)
    if start:
        clauses.append(f"{STAMP}>=julianday(?)")
        params.append(start.isoformat())
    if end:
        clauses.append(f"{STAMP}<julianday(?)")
        params.append((end + timedelta(microseconds=1)).isoformat())
    where = " AND ".join(clauses) or "1"
    return db.execute(f"SELECT * FROM reader_messages WHERE {where} ORDER BY {STAMP} DESC,message_id DESC", params)


def _lookup(db, source_id, group_id, msg_id):
    row = db.execute(
        "SELECT * FROM reader_messages WHERE source_id=? AND group_id=? AND message_id=?",
        (source_id, group_id, msg_id),
    ).fetchone()
    if row is None:
        raise ValueError("找不到指定消息")
    return row


def _adjacent(db, row, before: bool, limit: int):
    op, order = ("<", "DESC") if before else (">", "ASC")
    query = f"""SELECT * FROM reader_messages WHERE source_id=? AND group_id=?
                AND ({STAMP},message_id) {op} (julianday(?),?)
                ORDER BY {STAMP} {order},message_id {order} LIMIT ?"""
    rows = db.execute(query, (row["source_id"], row["group_id"], row["timestamp"], row["message_id"], limit)).fetchall()
    return list(reversed(rows)) if before else rows


def _page(rows, page, page_size):
    values = list(rows)
    start = (page - 1) * page_size
    selected = values[start:start + page_size]
    return {"messages": [_public_message(row) for row in selected], "page": page,
            "page_size": page_size, "total": len(values), "has_more": start + page_size < len(values)}


def _save_attachment(settings, source, ref):
    if not hasattr(source, "materialize_attachment"):
        return {"status": "unavailable", "message": "当前来源不支持本地附件复制"}
    try:
        cached = Path(source.materialize_attachment(ref)).resolve()
    except Exception as exc:
        return {"status": "unavailable", "message": str(exc)[:240]}
    target_dir = Path(settings.get("download_dir") or Path.home() / "Downloads" / "DiscordDesktopReader")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / _safe_name(ref.get("name") or cached.name)
    variant = "original"
    copy = source.attachments.archived_copy(ref)
    if copy is not None and cached == copy.resolve():
        variant = "usable_copy"
        target = target.with_name(f"{target.stem} - 副本{cached.suffix}")
    for index in range(1000):
        candidate = target if index == 0 else target.with_name(f"{target.stem} ({index}){target.suffix}")
        if not candidate.exists():
            shutil.copyfile(cached, candidate)
            return {"status": "saved", "path": str(candidate), "name": candidate.name,
                    "size_bytes": candidate.stat().st_size, "variant": variant}
    return {"status": "unavailable", "message": "下载目录中同名文件过多"}


def create_server(settings: dict) -> MCPServer:
    server = MCPServer("discord-desktop-reader")
    tracker = None
    tracker_lock = threading.Lock()

    @server.tool(annotations=READ_ONLY, structured_output=True)
    async def list_groups(name: Keyword = "", page: Page = 1, page_size: PageSize = 30) -> dict[str, Any]:
        """列出本地 Discord 缓存中已归档的频道、线程和论坛帖子。"""
        def query():
            with open_archive(settings) as db:
                rows = db.execute("""SELECT g.source_id,g.group_id,g.name,g.metadata_json,
                    (SELECT COUNT(*) FROM reader_messages m WHERE m.source_id=g.source_id AND m.group_id=g.group_id) AS messages,
                    (SELECT MAX(timestamp) FROM reader_messages m WHERE m.source_id=g.source_id AND m.group_id=g.group_id) AS latest
                    FROM reader_groups g ORDER BY g.name,g.group_id""").fetchall()
                values = [dict(row) for row in rows if not name or name.casefold() in row["name"].casefold()]
                start = (page - 1) * page_size
                return {"groups": values[start:start + page_size], "page": page, "page_size": page_size,
                        "total": len(values), "has_more": start + page_size < len(values)}
        return await to_thread.run_sync(query)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    async def source_health() -> list[dict[str, Any]]:
        """查看 Discord Desktop 本地来源健康状态。"""
        def query():
            with open_archive(settings) as db:
                return [dict(row) for row in db.execute("SELECT * FROM reader_sources ORDER BY source_id")]
        return await to_thread.run_sync(query)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    async def search_messages(query: Keyword = "", source_id: Identifier | None = None,
                              group_id: Identifier | None = None, date_from: date | None = None,
                              date_to: date | None = None, page: Page = 1,
                              page_size: PageSize = 15) -> dict[str, Any]:
        """搜索本地 Discord 消息原文。"""
        def search():
            start, end = _dates(date_from, date_to)
            with open_archive(settings) as db:
                rows = [row for row in _message_rows(db, source_id, group_id, start, end)
                        if not query or query.casefold() in row["text"].casefold()]
                return _page(rows, page, page_size)
        return await to_thread.run_sync(search)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    async def search_shares(source_id: Identifier | None = None, group_id: Identifier | None = None,
                            kind: Literal["all", "file", "image", "video", "audio"] = "all",
                            query: Keyword = "", page: Page = 1,
                            page_size: PageSize = 15) -> dict[str, Any]:
        """按附件类型、文件名和消息文本搜索本地 Discord 分享。"""
        def search():
            with open_archive(settings) as db:
                values = []
                for row in _message_rows(db, source_id, group_id):
                    refs = _references(row)
                    matched = [ref for ref in refs if kind == "all" or ref.get("kind") == kind]
                    if not matched:
                        continue
                    haystack = " ".join([row["text"], *(str(ref.get("name") or "") for ref in matched)]).casefold()
                    if query and query.casefold() not in haystack:
                        continue
                    values.append(row)
                return _page(values, page, page_size)
        return await to_thread.run_sync(search)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    async def get_message_context(source_id: Identifier, group_id: Identifier, msg_id: Identifier,
                                  direction: Literal["around", "before", "after"] = "around",
                                  cursor: Identifier | None = None) -> dict[str, Any]:
        """查看本地 Discord 消息及同一频道或帖子的前后文。"""
        def query():
            with open_archive(settings) as db:
                row = _lookup(db, source_id, group_id, msg_id)
                if direction == "around":
                    rows = _adjacent(db, row, True, 2) + [row] + _adjacent(db, row, False, 2)
                else:
                    if cursor is None:
                        raise ValueError("翻页时需要 cursor")
                    rows = _adjacent(db, _lookup(db, source_id, group_id, cursor), direction == "before", 20)
                return {"messages": [_public_message(item) for item in rows],
                        "first_id": rows[0]["message_id"] if rows else None,
                        "last_id": rows[-1]["message_id"] if rows else None}
        return await to_thread.run_sync(query)

    @server.tool(annotations=LOCAL_WRITE, structured_output=True)
    async def update_messages(source_id: Identifier | None = None, group_id: Identifier | None = None,
                              days: int = 30) -> dict[str, Any]:
        """刷新本地 Discord 缓存并导入新增消息。"""
        def update():
            with open_service(settings) as service:
                if source_id and group_id:
                    return service.sync(source_id, group_id, window_days=days)
                results = service.sync_all(window_days=days)
                return {"results": results, "inserted": sum(item.get("inserted", 0) for item in results)}
        return await to_thread.run_sync(update)

    @server.tool(annotations=LOCAL_WRITE, structured_output=True)
    async def start_history_tracking(group_id: Identifier | None = None, enable_console: bool = False,
                                     guild_id: Identifier | None = None, restart_discord: bool = False,
                                     through_known: bool = False, manual: bool = False,
                                     download_attachments: bool = True) -> dict[str, Any]:
        """指定帖子 ID 时自动在 Discord App 打开并追踪。restart_discord 允许重启当前客户端。"""
        def start():
            nonlocal tracker
            with tracker_lock:
                if tracker is not None and tracker.running:
                    raise ValueError("已有追踪会话。请先停止它，再选择另一个帖子。")
                if group_id and not (manual or enable_console):
                    from .native_tracking import NativeTracking
                    session = NativeTracking(settings, group_id, guild_id, restart_discord=restart_discord,
                                             through_known=through_known, download_attachments=download_attachments)
                    session.start()
                    tracker = session
                    return session.status()
                session = DesktopTracker(settings, group_id, download_attachments=download_attachments)
                try:
                    restart = enable_console and enable_desktop_console(session.source.desktop_path)
                    session.start()
                except BaseException:
                    session.stop()
                    raise
                tracker = session
                return {**session.status(), "copied_to_clipboard": True, "discord_restart_required": restart}
        return await to_thread.run_sync(start)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    async def history_tracking_status() -> dict[str, Any]:
        """查看本机接收器是否已连接，以及本轮新增的归档消息数。"""
        with tracker_lock:
            return tracker.status() if tracker is not None else {"status": "stopped"}

    @server.tool(annotations=LOCAL_WRITE, structured_output=True)
    async def stop_history_tracking() -> dict[str, Any]:
        """关闭本机历史追踪接收器，保留已经写入的归档。"""
        def stop():
            nonlocal tracker
            with tracker_lock:
                if tracker is not None:
                    tracker.stop()
                    tracker = None
            return {"status": "stopped"}
        return await to_thread.run_sync(stop)

    @server.tool(annotations=LOCAL_WRITE, structured_output=True)
    async def download_attachment(source_id: Identifier, group_id: Identifier, msg_id: Identifier,
                                  attachment_id: Annotated[str, Field(pattern="^[0-9a-f]{64}$")]) -> dict[str, Any]:
        """把指定消息中的本地缓存附件复制到下载目录。"""
        def download():
            with open_archive(settings) as db:
                row = _lookup(db, source_id, group_id, msg_id)
                refs = _references(row)
                for index, ref in enumerate(refs):
                    if _attachment_key(ref, index) == attachment_id:
                        service = make_service(settings, writable=False)
                        try:
                            return _save_attachment(settings, service.sources[source_id], ref)
                        finally:
                            for source in service.sources.values():
                                source.close()
                raise ValueError("附件标识已变化，请重新搜索消息")
        return await to_thread.run_sync(download)

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    settings = load_settings(args.config)
    if not settings.get("store_path"):
        parser.error("store_path is required")
    create_server(settings).run(transport="stdio")


if __name__ == "__main__":
    main()
