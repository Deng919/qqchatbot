"""Read Discord guild channels and forum posts through the official Bot API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import mimetypes
import os
from pathlib import Path
import re
import time
from typing import Any

import httpx

from ..attachments import AttachmentResolver, AttachmentUnavailable
from ..models import GroupRecord, MessageRecord, SenderRecord, SourceHealth
from ..protocol import MessageSource, ReaderError


DISCORD_EPOCH_MS = 1_420_070_400_000
MESSAGE_CHANNEL_TYPES = {0, 5}
THREAD_PARENT_TYPES = {0, 5, 15, 16}
FORUM_CHANNEL_TYPES = {15, 16}


@dataclass(frozen=True)
class DiscordSourceConfig:
    source_id: str
    account_id: str
    guild_id: str
    token: str = ""
    token_env: str = "DISCORD_BOT_TOKEN"
    guild_name: str = ""
    api_base: str = "https://discord.com/api/v10"
    attachment_cache_dir: Path | None = None
    include_archived: bool = True
    max_thread_pages: int = 100
    request_timeout: float = 30.0


class DiscordAPI:
    def __init__(self, token: str, *, base_url: str, timeout: float = 30.0,
                 client: httpx.Client | None = None):
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bot {token}", "User-Agent": "QQWeChatReader/Discord"},
            timeout=timeout,
        )
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def request(self, method: str, path: str, *, params: dict[str, Any] | None = None) -> Any:
        if not self.token:
            raise ReaderError("Discord Bot Token 未配置")
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        for attempt in range(3):
            try:
                response = self.client.request(method, url, params=params)
            except httpx.HTTPError as exc:
                raise ReaderError(f"Discord 请求失败: {exc}") from exc
            if response.status_code == 429 and attempt < 2:
                try:
                    retry_after = float(response.json().get("retry_after", 1))
                except (ValueError, TypeError):
                    retry_after = 1
                time.sleep(min(max(retry_after, 0), 10))
                continue
            if response.status_code >= 400:
                detail = response.text[:300].replace("\n", " ")
                if response.status_code in (401, 403):
                    raise ReaderError(f"Discord 权限不足或 Token 无效 ({response.status_code})")
                raise ReaderError(f"Discord API {response.status_code}: {detail}")
            try:
                return response.json()
            except ValueError as exc:
                raise ReaderError("Discord 返回了无效 JSON") from exc
        raise ReaderError("Discord 请求触发速率限制")


class DiscordAttachmentProvider:
    """Download a Discord CDN attachment only after an explicit request."""

    def __init__(self, api: DiscordAPI, cache_dir: str | Path | None):
        self.api = api
        self.cache_dir = Path(cache_dir).resolve() if cache_dir else None

    def inspect(self, reference: dict[str, Any]):
        path = str(reference.get("path") or "").strip()
        if path and Path(path).is_file():
            return AttachmentResolver().inspect(reference)
        if reference.get("url"):
            from ..attachments import AttachmentResolution
            return AttachmentResolution(status="remote_only", reason="Discord CDN 原件尚未下载")
        from ..attachments import AttachmentResolution
        return AttachmentResolution(status="missing", reason="附件没有可用 URL")

    def resolve_message(self, message) -> list[dict[str, Any]]:
        return [{**ref, "resolution": self.inspect(ref).to_dict()} for ref in message.attachments]

    def materialize(self, reference: dict[str, Any], *, name: str | None = None) -> Path:
        if self.cache_dir is None:
            raise AttachmentUnavailable("Discord 附件缓存目录未配置")
        url = str(reference.get("url") or "")
        if not url.startswith(("https://", "http://")):
            raise AttachmentUnavailable("Discord 附件 URL 无效")
        filename = _safe_filename(name or reference.get("name") or "attachment")
        key = str(reference.get("id") or hashlib.sha256(url.encode()).hexdigest())
        target_dir = self.cache_dir / "discord" / key
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / filename
        if target.is_file() and (not reference.get("size") or target.stat().st_size == int(reference["size"])):
            return target
        temporary = target.with_name(target.name + ".part")
        try:
            with self.api.client.stream("GET", url, timeout=60) as response:
                if response.status_code >= 400:
                    raise AttachmentUnavailable(f"Discord 附件下载失败 ({response.status_code})")
                size = 0
                with temporary.open("wb") as output:
                    for chunk in response.iter_bytes(1024 * 1024):
                        output.write(chunk)
                        size += len(chunk)
            expected = reference.get("size")
            if expected is not None and size != int(expected):
                raise AttachmentUnavailable("Discord 附件大小与元数据不一致")
            temporary.replace(target)
            return target
        finally:
            temporary.unlink(missing_ok=True)


class DiscordReader(MessageSource):
    """Read accessible Discord guild history without sending messages."""

    platform = "discord"

    def __init__(self, source: DiscordSourceConfig, *, client: httpx.Client | None = None):
        self.source = source
        self.source_id = source.source_id
        self.account_id = source.account_id
        token = source.token or os.environ.get(source.token_env, "")
        self.api = DiscordAPI(token, base_url=source.api_base, timeout=source.request_timeout, client=client)
        self.attachments = DiscordAttachmentProvider(self.api, source.attachment_cache_dir)
        self._groups: dict[str, GroupRecord] = {}
        self._channels: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        self.api.close()

    def _guild_channels(self) -> list[dict[str, Any]]:
        channels = self.api.request("GET", f"/guilds/{self.source.guild_id}/channels")
        if not isinstance(channels, list):
            raise ReaderError("Discord 频道列表格式无效")
        self._channels = {str(item.get("id")): item for item in channels if item.get("id")}
        return channels

    def _active_threads(self) -> list[dict[str, Any]]:
        payload = self.api.request("GET", f"/guilds/{self.source.guild_id}/threads/active")
        return list(payload.get("threads", [])) if isinstance(payload, dict) else []

    def _archived_threads(self, parent_id: str) -> list[dict[str, Any]]:
        threads: list[dict[str, Any]] = []
        before = None
        for _ in range(max(1, self.source.max_thread_pages)):
            params: dict[str, Any] = {"limit": 100}
            if before:
                params["before"] = before
            try:
                payload = self.api.request("GET", f"/channels/{parent_id}/threads/archived/public", params=params)
            except ReaderError as exc:
                if "403" in str(exc) or "权限不足" in str(exc):
                    return threads
                raise
            page = payload.get("threads", []) if isinstance(payload, dict) else []
            if not page:
                break
            threads.extend(page)
            if not payload.get("has_more") or len(page) < 100:
                break
            oldest = min(page, key=lambda item: _thread_sort_key(item))
            before = oldest.get("archive_timestamp") or _timestamp_from_snowflake(oldest.get("id"))
            if not before:
                break
        return threads

    def _thread_groups(self) -> list[dict[str, Any]]:
        known: dict[str, dict[str, Any]] = {}
        for item in self._active_threads():
            if item.get("id"):
                known[str(item["id"])] = item
        if self.source.include_archived:
            for parent in self._channels.values():
                if int(parent.get("type", -1)) in THREAD_PARENT_TYPES:
                    for item in self._archived_threads(str(parent["id"])):
                        if item.get("id"):
                            known[str(item["id"])] = item
        return list(known.values())

    def discover_groups(self) -> list[GroupRecord]:
        channels = self._guild_channels()
        groups: list[GroupRecord] = []
        parents = {str(item.get("id")): item for item in channels if item.get("id")}
        for channel in channels:
            channel_type = int(channel.get("type", -1))
            if channel_type not in MESSAGE_CHANNEL_TYPES:
                continue
            channel_id = str(channel["id"])
            name = f"#{channel.get('name') or channel_id}"
            groups.append(self._group(channel_id, name, channel, container_type="channel"))
        for thread in self._thread_groups():
            thread_id = str(thread["id"])
            parent = parents.get(str(thread.get("parent_id")), {})
            parent_name = f"#{parent.get('name')}" if parent.get("name") else str(thread.get("parent_id") or "thread")
            title = str(thread.get("name") or thread_id)
            groups.append(self._group(thread_id, f"{parent_name} / {title}", thread,
                                      container_type="forum_post" if int(parent.get("type", -1)) in FORUM_CHANNEL_TYPES else "thread"))
        self._groups = {group.group_id: group for group in groups}
        return groups

    def _group(self, group_id: str, name: str, data: dict[str, Any], *, container_type: str) -> GroupRecord:
        metadata = {
            "guild_id": self.source.guild_id,
            "channel_type": int(data.get("type", -1)),
            "container_type": container_type,
            "parent_id": str(data.get("parent_id") or ""),
            "url": f"https://discord.com/channels/{self.source.guild_id}/{group_id}",
        }
        return GroupRecord(self.platform, self.account_id, group_id, name,
                           native_group_id=group_id, metadata=metadata)

    def read_messages(self, group_id: str, start: datetime, end: datetime):
        group = self._groups.get(str(group_id))
        if group is None:
            self.discover_groups()
            group = self._groups.get(str(group_id))
        if group is None:
            raise ReaderError(f"Discord 频道或帖子不存在: {group_id}")
        before = None
        for _ in range(max(1, self.source.max_thread_pages)):
            params: dict[str, Any] = {"limit": 100}
            if before:
                params["before"] = before
            page = self.api.request("GET", f"/channels/{group_id}/messages", params=params)
            if not isinstance(page, list) or not page:
                break
            oldest: datetime | None = None
            for payload in page:
                message = self._message(group, payload)
                oldest = message.timestamp if oldest is None else min(oldest, message.timestamp)
                if start <= message.timestamp <= end:
                    yield message
            if oldest is not None and oldest < start:
                break
            before = str(page[-1].get("id") or "")
            if not before or len(page) < 100:
                break

    def _message(self, group: GroupRecord, payload: dict[str, Any]) -> MessageRecord:
        message_id = str(payload.get("id") or "")
        timestamp = _parse_timestamp(payload.get("timestamp")) or _timestamp_from_snowflake(message_id)
        if timestamp is None:
            raise ReaderError(f"Discord 消息缺少有效时间: {message_id}")
        author = payload.get("author") or {}
        sender_id = str(author.get("id") or "")
        display = str(author.get("global_name") or author.get("username") or sender_id or "未知成员")
        attachments = tuple(_attachment_ref(item, message_id) for item in payload.get("attachments", []) if isinstance(item, dict))
        reference = payload.get("message_reference")
        if reference:
            kind = "reply"
        elif group.metadata.get("container_type") == "forum_post" and message_id == group.group_id:
            kind = "forum_post"
        else:
            kind = "text"
        raw = {"discord": payload, "guild_id": self.source.guild_id, "channel_id": group.group_id,
               "parent_id": group.metadata.get("parent_id", "")}
        return MessageRecord(self.platform, self.account_id, group.group_id, group.name, message_id,
                             timestamp, SenderRecord(self.platform, sender_id=sender_id, display_name=display),
                             kind, str(payload.get("content") or ""), attachments, raw, self.source_id,
                             datetime.now(timezone.utc))

    def health(self) -> SourceHealth:
        checked = datetime.now(timezone.utc)
        try:
            guild = self.api.request("GET", f"/guilds/{self.source.guild_id}")
            if isinstance(guild, dict) and guild.get("name") and not self.source.guild_name:
                self.source = DiscordSourceConfig(**{**self.source.__dict__, "guild_name": str(guild["name"])})
            return SourceHealth(self.source_id, self.platform, "ok", checked, checked)
        except ReaderError as exc:
            return SourceHealth(self.source_id, self.platform, "unavailable", checked,
                                error_code="permission_denied" if "权限" in str(exc) else "source_unavailable")

    def attachment_status(self, message):
        return self.attachments.resolve_message(message)

    def load_attachment(self, message, index=0):
        if index < 0 or index >= len(message.attachments):
            raise AttachmentUnavailable("attachment index is out of range")
        return self.attachments.materialize(message.attachments[index])

    def materialize_attachment(self, reference: dict[str, Any]) -> Path:
        return self.attachments.materialize(reference)


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _timestamp_from_snowflake(value: Any) -> datetime | None:
    try:
        milliseconds = (int(value) >> 22) + DISCORD_EPOCH_MS
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc)


def _thread_sort_key(item: dict[str, Any]):
    return _parse_timestamp(item.get("archive_timestamp")) or _timestamp_from_snowflake(item.get("id")) or datetime.min.replace(tzinfo=timezone.utc)


def _attachment_ref(item: dict[str, Any], message_id: str) -> dict[str, Any]:
    content_type = str(item.get("content_type") or mimetypes.guess_type(str(item.get("filename") or ""))[0] or "")
    kind = "image" if content_type.startswith("image/") else "video" if content_type.startswith("video/") else "audio" if content_type.startswith("audio/") else "file"
    attachment_id = str(item.get("id") or hashlib.sha256(str(item.get("url") or item.get("filename") or message_id).encode()).hexdigest())
    ref = {"key": f"discord:{attachment_id}", "id": attachment_id, "kind": kind,
           "name": str(item.get("filename") or "attachment")[:200], "size": int(item["size"]) if item.get("size") is not None else None,
           "content_type": content_type, "url": str(item.get("url") or ""), "proxy_url": str(item.get("proxy_url") or ""),
           "remote_available": bool(item.get("url")), "availability": "remote_only" if item.get("url") else "missing",
           "message_id": message_id, "path": "", "md5": ""}
    for key in ("width", "height"):
        if item.get(key) is not None:
            ref[key] = int(item[key])
    return ref


def _safe_filename(value: str) -> str:
    name = Path(str(value)).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return (name or "attachment")[:200]
