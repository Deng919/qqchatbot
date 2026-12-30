"""Receive the embedded desktop tracker on loopback and write to the local archive."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
from tempfile import NamedTemporaryFile
import threading

from .cli import make_service
from .attachments import AttachmentUnavailable
from .discord_desktop import _attachment_ref, _snowflake
from .models import GroupRecord, MessageRecord, SenderRecord, SourceHealth
from .store import MessageStore
from .tracker_downloads import download_attachment


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ORIGINS = {"https://discord.com", "https://canary.discord.com", "https://ptb.discord.com", "https://discordapp.com"}
ENDPOINTS = {"/track-channel", "/track-users", "/track-messages"}
MAX_BATCH_BYTES = 8 * 1024 * 1024
DEVTOOLS_SETTING = "DANGEROUS_ENABLE_DEVTOOLS_ONLY_ENABLE_IF_YOU_KNOW_WHAT_YOURE_DOING"


def build_script(port: int, token: str, group_id: str | None = None, *,
                 auto_scroll: bool = False, through_known: bool = False) -> str:
    assets = files(__package__).joinpath("tracker_assets")

    def read(name):
        return assets.joinpath(name).read_text(encoding="utf-8")

    modules = "\n".join(read(f"{name}.js") for name in ("webpack", "discord", "dom", "settings", "gui", "state"))
    return (read("bootstrap.js").replace("/*[IMPORTS]*/", modules)
            .replace("/*[ORIGINS]*/", json.dumps(sorted(ORIGINS)))
            .replace("/*[CHANNEL]*/", json.dumps(group_id))
            .replace("/*[AUTOSCROLL]*/", json.dumps(auto_scroll))
            .replace("/*[THROUGH_KNOWN]*/", json.dumps(through_known))
            .replace("= 0; /*[PORT]*/", f"= {port};")
            .replace('"/*[TOKEN]*/"', json.dumps(token))
            .replace("/*[CSS-CONTROLLER]*/", read("controller.css"))
            .replace("/*[CSS-SETTINGS]*/", read("settings.css"))
            .replace("/*[DEBUGGER]*/", "")
            .replace("Discord History Tracker", "Discord Desktop Reader")
            .replace("DHT_", "DISCORD_DESKTOP_READER_"))


def copy_tracking_script(script: str) -> None:
    if os.name != "nt":
        raise RuntimeError("当前追踪入口使用 Windows 剪贴板")
    subprocess.run([
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
        "[Console]::InputEncoding=[System.Text.UTF8Encoding]::new($false); "
        "Set-Clipboard -Value ([Console]::In.ReadToEnd())",
    ], input=script.encode("utf-8"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)


def enable_desktop_console(desktop_path) -> bool:
    path = desktop_path / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8-sig"))
    if settings.get(DEVTOOLS_SETTING) is True:
        return False
    settings[DEVTOOLS_SETTING] = True
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix="reader-settings-",
                                suffix=".json", delete=False) as output:
            temporary = Path(output.name)
            json.dump(settings, output, ensure_ascii=False, indent=2)
            output.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


def _id(value) -> str:
    identifier = _snowflake(value)
    if not identifier:
        raise ValueError("Discord ID 无效")
    return identifier


def _name(value) -> str:
    return str(value or "").strip()[:200]


class DesktopTracker:
    def __init__(self, settings: dict, group_id: str | None = None, *, download_attachments: bool = True):
        self.store_path = settings["store_path"]
        self.source = next(iter(make_service(settings, writable=False).sources.values()))
        self.group_id = _id(group_id) if group_id else None
        self.channel: GroupRecord | None = None
        self.users: dict[str, str] = {}
        self.batches = 0
        self.received = 0
        self.inserted = 0
        self.attachments_pending = 0
        self.attachments_saved = 0
        self.attachment_copies_saved = 0
        self.attachments_failed = 0
        self._lock = threading.Lock()
        self._attachment_requests: set[tuple[str, str]] = set()
        self._token = secrets.token_urlsafe(32)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.tracker = self
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._downloads = (ThreadPoolExecutor(max_workers=3) if download_attachments and self.source.attachments.cache_dir
                           else None)

    @property
    def port(self) -> int:
        return self._server.server_port

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def start(self, *, clipboard: bool = True) -> None:
        try:
            if clipboard:
                copy_tracking_script(self.script())
            self._thread.start()
        except Exception:
            self._server.server_close()
            raise

    def stop(self, *, cancel_downloads: bool = False) -> None:
        if self._thread.is_alive():
            self._server.shutdown()
            self._thread.join()
        self._server.server_close()
        with self._lock:
            pool, self._downloads = self._downloads, None
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=cancel_downloads)

    def script(self, *, auto_scroll: bool = False, through_known: bool = False) -> str:
        return build_script(self.port, self._token, self.group_id, auto_scroll=auto_scroll, through_known=through_known)

    def status(self) -> dict:
        with self._lock:
            return {"status": "connected" if self.channel else "waiting_for_client",
                    "port": self.port, "group_id": self.group_id,
                    "group_name": self.channel.name if self.channel else "", "batches": self.batches,
                    "received": self.received, "inserted": self.inserted,
                    "attachments_pending": self.attachments_pending, "attachments_saved": self.attachments_saved,
                    "attachment_copies_saved": self.attachment_copies_saved, "attachments_failed": self.attachments_failed}

    def accept(self, endpoint: str, data, user_agent: str = "") -> str:
        with self._lock:
            if endpoint == "/track-channel":
                self._select_channel(data)
                return ""
            if self.channel is None:
                raise ValueError("请先打开目标频道或帖子")
            if not isinstance(data, list):
                raise ValueError("预期为列表")
            if endpoint == "/track-users":
                for user in data:
                    identifier = _id(user["id"])
                    self.users[identifier] = _name(user.get("displayName") or user.get("name")) or identifier
                return ""
            messages = list(self._messages(data))
            with closing(MessageStore(self.store_path)) as store:
                inserted, _, _ = store.ingest(messages, fill_attachments=True)
            self.batches += 1
            self.received += len(data)
            self.inserted += inserted
            if self._downloads is not None:
                for message in messages:
                    for reference in message.attachments:
                        key = reference["id"], reference["url"]
                        if key not in self._attachment_requests:
                            self._attachment_requests.add(key)
                            self.attachments_pending += 1
                            future = self._downloads.submit(self._download, reference, user_agent)
                            future.add_done_callback(self._download_cancelled)
            return "1" if inserted else "0"

    def _download(self, reference: dict, user_agent: str) -> None:
        saved, failed = None, False
        try:
            saved = download_attachment(self.source.attachments, reference, self.source.source.max_file_bytes, user_agent)
        except (AttachmentUnavailable, HTTPException, OSError, ValueError):
            failed = self.source.attachments.archived_copy(reference) is None
        finally:
            with self._lock:
                self.attachments_saved += saved is not None
                self.attachment_copies_saved += saved == "usable_copy"
                self.attachments_failed += failed
                self.attachments_pending -= 1

    def _download_cancelled(self, future) -> None:
        if future.cancelled():
            with self._lock:
                self.attachments_pending -= 1

    def _select_channel(self, data: dict) -> None:
        server, channel = data["server"], data["channel"]
        group_id = _id(channel["id"])
        server_id = _id(server["id"])
        if self.group_id is not None and group_id != self.group_id:
            raise ValueError("当前追踪已锁定到另一个频道或帖子")
        config = self.source.source
        if server["type"] in {"DM", "GROUP"}:
            if not config.include_dms or config.guild_id:
                raise ValueError("当前配置未授权归档私聊")
            server_id = "@me"
        elif server["type"] != "SERVER" or (config.guild_id and server_id != config.guild_id):
            raise ValueError("当前服务器不在归档配置范围内")

        parent = channel.get("extra", {}).get("parent") or channel.get("parentId")
        group = GroupRecord(self.source.platform, self.source.account_id, group_id,
                            _name(channel.get("name")) or f"channel-{group_id[-6:]}", group_id,
                            metadata={"guild_id": server_id, "parent_id": _snowflake(parent) or "",
                                      "source": "discord_desktop_tracker"})
        now = datetime.now(timezone.utc)
        with closing(MessageStore(self.store_path)) as store:
            store.register_source(self.source, SourceHealth(self.source.source_id, self.source.platform, "ok", now, now))
            store.upsert_groups(self.source.source_id, [group])
        self.group_id, self.channel = group_id, group

    def _messages(self, rows):
        group, now = self.channel, datetime.now(timezone.utc)
        for row in rows:
            message_id, sender_id, group_id = _id(row["id"]), _id(row["sender"]), _id(row["channel"])
            if group_id != group.group_id or not isinstance(row["text"], str):
                raise ValueError("消息不属于当前追踪范围或缺少正文")
            timestamp = EPOCH + timedelta(milliseconds=int(row["timestamp"]))
            reply_to = _snowflake(row.get("repliedToId")) or ""
            message_type = "reply" if reply_to else "text"
            if not reply_to and group.metadata["parent_id"] and message_id == group_id:
                message_type = "thread_starter"
            attachments = tuple(_attachment_ref({"id": _id(ref["id"]), "filename": ref["name"],
                                                 "size": ref["size"], "url": ref["url"],
                                                 "content_type": ref.get("type")}, message_id)
                                for ref in row.get("attachments", []))
            yield MessageRecord(group.platform, group.account_id, group_id, group.name, message_id, timestamp,
                                SenderRecord(group.platform, sender_id, self.users.get(sender_id, sender_id)),
                                message_type, row["text"], attachments,
                                {"source": "discord_desktop_tracker", "reply_to_message_id": reply_to,
                                 "edit_timestamp_ms": row.get("editTimestamp"), "embeds": row.get("embeds", [])},
                                self.source.source_id, now)


class _Handler(BaseHTTPRequestHandler):
    timeout = 8

    def log_message(self, *_):
        pass

    def _allowed(self) -> bool:
        return (self.path in ENDPOINTS and self.headers.get("Origin") in ORIGINS
                and self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}")

    def _reply(self, status: int, text: str = "") -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        if self._allowed():
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Vary", "Origin")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        if not self._allowed():
            self._reply(403)
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "POST")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-DHT-Token")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()

    def do_POST(self) -> None:
        tracker = self.server.tracker
        if not self._allowed() or not secrets.compare_digest(
            self.headers.get("X-DHT-Token", "").encode(), tracker._token.encode(),
        ):
            self._reply(403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._reply(400)
            return
        if not 0 < length <= MAX_BATCH_BYTES:
            self._reply(413)
            return
        try:
            result = tracker.accept(self.path, json.loads(self.rfile.read(length)), self.headers.get("User-Agent", "")[:512])
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            self._reply(400, "归档拒绝了该批次。请确认 Discord 当前显示的是已选中的目标频道或帖子。")
        except (OSError, sqlite3.Error, RuntimeError) as exc:
            self._reply(503, f"本机归档暂时不可用 ({type(exc).__name__})")
        else:
            self._reply(200, result)
