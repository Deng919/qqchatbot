"""Read classifiable Discord Desktop cache payloads without network access."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import gzip
import hashlib
from io import BytesIO
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import ctypes
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit
import zlib

try:
    from ccl_chromium_reader.ccl_chromium_cache import ChromiumBlockFileCache
except ImportError:  # pragma: no cover - exercised when optional cache parser is absent
    ChromiumBlockFileCache = None

from .attachments import AttachmentResolution, AttachmentUnavailable, discord_attachment_path
from .models import GroupRecord, MessageRecord, SenderRecord, SourceHealth
from .protocol import MessageSource, ReaderError


DISCORD_EPOCH_MS = 1_420_070_400_000
MAX_OBJECT_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_FILE_BYTES = 64 * 1024 * 1024
IMAGE_COPY_FORMATS = {"PNG": ".png", "WEBP": ".webp", "JPEG": ".jpg", "GIF": ".gif"}
DIRECT_MESSAGE_GUILD_ID = "@me"
SKIP_DIRS = {"blob_storage", "crashpad", "gpucache", "gpu-cache", "shadercache", "widevinecdm"}
SNOWFLAKE_RE = re.compile(r"^[0-9]{12,24}$")
CHANNEL_ROUTE_RE = re.compile(
    rb"(?:https://(?:(?:canary|ptb)\.)?discord\.com|/api/v[0-9]+)?/channels/(?:@me|[0-9]{12,24})/[0-9]{12,24}"
)
ROUTE_PAIR_RE = re.compile(rb"/channels/(?:@me|[0-9]{12,24})/[0-9]{12,24}")
API_CHANNEL_RE = re.compile(rb"/api/v[0-9]+/channels/([0-9]{12,24})")
CDN_URL_RE = re.compile(rb"https?://(?:cdn\.discordapp\.com|media\.discordapp\.net)/[^\s\"']+")


@dataclass(frozen=True)
class DiscordDesktopSourceConfig:
    source_id: str
    account_id: str = "desktop"
    desktop_path: Path | None = None
    guild_id: str = ""
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    full_cache: bool = False
    include_dms: bool = True
    attachment_cache_dir: Path | None = None
    snapshot_cache_dir: Path | None = None
    parse_block_cache: bool = True


class DiscordDesktopAttachmentProvider:
    def __init__(self, cache_files: dict[str, tuple[Path, int]], cache_dir: str | Path | None):
        self.cache_files = cache_files
        self.cache_dir = Path(cache_dir).resolve() if cache_dir else None

    def inspect(self, reference: dict[str, Any]) -> AttachmentResolution:
        url = str(reference.get("url") or "")
        archived = self.archived_path(reference)
        entry = (archived, 0) if archived else self.cache_files.get(_attachment_url_key(url))
        if entry and entry[0].is_file():
            path, offset = entry
            size = path.stat().st_size - offset
            if size >= 0 and reference.get("size") in (None, size):
                return AttachmentResolution(status="available", path=str(path), size=size,
                                            mime_type=str(reference.get("content_type") or ""))
        if copy := self.archived_copy(reference):
            return AttachmentResolution(status="usable_copy", path=str(copy), size=copy.stat().st_size,
                                        mime_type=mimetypes.guess_type(copy.name)[0] or "")
        if url:
            return AttachmentResolution(status="remote_only", reason="Discord Desktop 缓存中没有附件原件")
        return AttachmentResolution(status="missing", reason="附件没有本地缓存 URL")

    def resolve_message(self, message) -> list[dict[str, Any]]:
        return [{**ref, "resolution": self.inspect(ref).to_dict()} for ref in message.attachments]

    def _archive_target(self, reference: dict[str, Any], name: str | None = None) -> Path:
        if self.cache_dir is None:
            raise AttachmentUnavailable("Discord 本地附件归档目录未配置")
        key = str(reference.get("id") or "")
        if not re.fullmatch(r"[0-9]{1,24}", key):
            key = hashlib.sha256(str(reference.get("url") or reference.get("key") or key).encode()).hexdigest()
        return self.cache_dir / "discord" / key / _safe_filename(name or reference.get("name") or "attachment")

    def archived_path(self, reference: dict[str, Any], name: str | None = None) -> Path | None:
        if self.cache_dir is not None:
            target = self._archive_target(reference, name)
            try:
                if target.is_file() and reference.get("size") in (None, target.stat().st_size):
                    return target
            except OSError:
                return None
        return None

    def archived_copy(self, reference: dict[str, Any]) -> Path | None:
        if self.cache_dir is None or reference.get("kind") != "image":
            return None
        folder = self._archive_target(reference).parent / "image-copy"
        for suffix in IMAGE_COPY_FORMATS.values():
            path = folder / ("image" + suffix)
            if path.is_file():
                return path
        return None

    def save_image_copy(self, reference: dict[str, Any], data: bytes) -> Path:
        if self.cache_dir is None or reference.get("kind") != "image":
            raise AttachmentUnavailable("只归档可验证的图片副本")
        if copy := self.archived_copy(reference):
            return copy

        from PIL import Image, ImageSequence

        try:
            with Image.open(BytesIO(data), formats=tuple(IMAGE_COPY_FORMATS)) as image:
                suffix = IMAGE_COPY_FORMATS[image.format]
                if image.width * image.height > 25_000_000:
                    raise AttachmentUnavailable("图片副本超过解码大小限制")
                image.verify()
            with Image.open(BytesIO(data), formats=tuple(IMAGE_COPY_FORMATS)) as image:
                pixels = 0
                for frame in ImageSequence.Iterator(image):
                    pixels += frame.width * frame.height
                    if pixels > 25_000_000:
                        raise AttachmentUnavailable("图片副本超过解码大小限制")
                    frame.load()
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
            raise AttachmentUnavailable("图片副本无法完整解码") from exc
        target = self._archive_target(reference).parent / "image-copy" / ("image" + suffix)
        return self._write(target, len(data), lambda output: output.write(data))

    def materialize(self, reference: dict[str, Any], *, name: str | None = None,
                    body: bytes | Iterable[bytes] | None = None) -> Path:
        if archived := self.archived_path(reference, name):
            return archived
        target = self._archive_target(reference, name)
        entry = self.cache_files.get(_attachment_url_key(str(reference.get("url") or "")))
        if body is None and (not entry or not entry[0].is_file()):
            raise AttachmentUnavailable("Discord Desktop 缓存中没有附件原件")

        def write(output):
            if body is None:
                source, offset = entry
                with source.open("rb") as input_file:
                    input_file.seek(offset)
                    shutil.copyfileobj(input_file, output)
            elif isinstance(body, bytes):
                output.write(body)
            else:
                output.writelines(body)

        return self._write(target, reference.get("size"), write)

    def _write(self, target: Path, size: int | None, write) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=target.parent, prefix="attachment-", suffix=".part", delete=False) as output_file:
                temporary = Path(output_file.name)
                write(output_file)
            if size not in (None, temporary.stat().st_size):
                raise AttachmentUnavailable("本地缓存附件大小与原件不符")
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return target


class DiscordDesktopReader(MessageSource):
    """Read Discord messages already cached by the local desktop client."""

    platform = "discord"

    def __init__(self, source: DiscordDesktopSourceConfig):
        self.source = source
        self.source_id = source.source_id
        self.account_id = source.account_id
        self.desktop_path = (source.desktop_path or default_desktop_path()).expanduser().resolve()
        self._fingerprints: dict[str, tuple[int, int]] = {}
        self._channels: dict[str, dict[str, Any]] = {}
        self._routes: dict[str, str] = {}
        self._raw_messages: dict[str, dict[str, Any]] = {}
        self._messages: dict[str, MessageRecord] = {}
        self._attachment_files: dict[str, tuple[Path, int]] = {}
        self._block_attachment_keys: dict[str, str] = {}
        self._selected_guild_id = ""
        self._channel_history: list[str] = []
        self._scanned = False
        self.snapshot_cache_dir = (source.snapshot_cache_dir or _default_snapshot_cache_dir()).expanduser().resolve()
        self.attachments = DiscordDesktopAttachmentProvider(self._attachment_files, source.attachment_cache_dir)

    def close(self) -> None:
        return None

    def refresh(self) -> None:
        self._scanned = False
        self._scan()

    def _scan(self) -> None:
        if self._scanned:
            return
        if not self.desktop_path.is_dir():
            raise ReaderError(f"Discord Desktop 数据目录不存在: {self.desktop_path}")
        if self.source.parse_block_cache:
            self._scan_block_cache()
        for path in self._candidate_files():
            try:
                info = path.stat()
            except OSError:
                continue
            fingerprint = (info.st_size, info.st_mtime_ns)
            key = str(path)
            if self._fingerprints.get(key) == fingerprint:
                continue
            self._fingerprints[key] = fingerprint
            if info.st_size <= 0 or info.st_size > max(1, int(self.source.max_file_bytes)):
                continue
            data, data_path = self._read_candidate(path)
            if data is None:
                continue
            self._collect_local_route_hints(data)
            route, body, simple = cache_entry_parts(data)
            self._collect_cached_attachment(route, body, data_path, simple)
            if path.parent.name == "Cache_Data" and not self.source.full_cache:
                sniff = route[:1024 * 1024]
                if not (CHANNEL_ROUTE_RE.search(sniff) or API_CHANNEL_RE.search(sniff)):
                    continue
            self._collect_routes(route)
            payloads = [body]
            payloads.extend(extract_gzip_payloads(body, self.source.max_file_bytes))
            for payload in payloads:
                for raw in extract_json_values(payload):
                    try:
                        value = json.loads(raw.decode("utf-8", "replace"))
                    except (TypeError, ValueError):
                        continue
                    self._collect_value(value)
        self._rebuild_messages()
        self._apply_local_route_fallbacks()
        self._rebuild_messages()
        self._scanned = True

    def _apply_local_route_fallbacks(self) -> None:
        for channel_id in self._channel_history:
            if channel_id and not self._routes.get(channel_id) and self._selected_guild_id:
                self._routes[channel_id] = self._selected_guild_id

    def _scan_block_cache(self) -> None:
        self._block_attachment_keys.clear()
        if ChromiumBlockFileCache is None:
            return
        cache_root = self.desktop_path / "Cache" / "Cache_Data"
        if not (cache_root / "index").exists() or not any(cache_root.glob("data_*")):
            return
        staging = self.snapshot_cache_dir / "block-cache"
        staging.mkdir(parents=True, exist_ok=True)
        for path in cache_root.iterdir():
            if path.name != "index" and not path.name.startswith(("data_", "f_")):
                continue
            target = staging / path.name
            try:
                if target.is_file():
                    original, snapshot = path.stat(), target.stat()
                    if (original.st_size, original.st_mtime_ns) == (snapshot.st_size, snapshot.st_mtime_ns):
                        continue
                if os.name == "nt":
                    if not ctypes.windll.kernel32.CopyFileW(str(path), str(target), False):
                        continue
                else:
                    shutil.copy2(path, target)
            except OSError:
                continue
        try:
            cache = ChromiumBlockFileCache(staging)
        except Exception:
            return
        try:
            for key in cache.keys():
                route = str(key)
                if _is_discord_attachment_key(route):
                    for url in _cdn_urls_from_route(route):
                        self._block_attachment_keys[_attachment_url_key(url)] = route
                    continue
                if not _is_discord_payload_key(route):
                    continue
                try:
                    search_guild = _search_guild_from_route(route)
                    streams = cache.get_cachefile(key)
                    for stream in streams:
                        if not stream:
                            continue
                        for payload in [stream, *extract_gzip_payloads(stream, self.source.max_file_bytes)]:
                            for raw in extract_json_values(payload):
                                try:
                                    value = json.loads(raw.decode("utf-8", "replace"))
                                except (TypeError, ValueError):
                                    continue
                                if search_guild:
                                    self._collect_search_routes(value, search_guild)
                                self._collect_value(value)
                except Exception:
                    continue
        except Exception:
            return
        finally:
            try:
                cache.close()
            except Exception:
                pass

    def _collect_search_routes(self, value: Any, guild_id: str) -> None:
        if isinstance(value, dict):
            if _snowflake(value.get("id")) and _snowflake(value.get("channel_id")):
                self._routes.setdefault(str(value["channel_id"]), guild_id)
            for child in value.values():
                self._collect_search_routes(child, guild_id)
        elif isinstance(value, list):
            for child in value:
                self._collect_search_routes(child, guild_id)

    def _read_candidate(self, path: Path) -> tuple[bytes | None, Path]:
        try:
            return path.read_bytes(), path
        except OSError:
            if os.name != "nt":
                return None, path
            snapshot = self.snapshot_cache_dir / hashlib.sha256(str(path).encode()).hexdigest()[:24] / path.name
            try:
                snapshot.parent.mkdir(parents=True, exist_ok=True)
                copied = ctypes.windll.kernel32.CopyFileW(str(path), str(snapshot), False)
                if not copied:
                    return None, path
                return snapshot.read_bytes(), snapshot
            except OSError:
                return None, path

    def _candidate_files(self):
        for root, dirs, files in os.walk(self.desktop_path):
            dirs[:] = [name for name in dirs if name.casefold() not in SKIP_DIRS]
            for filename in files:
                path = Path(root) / filename
                suffix = path.suffix.casefold()
                clean = str(path).replace("\\", "/")
                if suffix in {".ldb", ".log", ".json", ".txt"} or "/Cache/Cache_Data/" in clean or "/Service Worker/CacheStorage/" in clean:
                    yield path

    def _collect_routes(self, data: bytes) -> None:
        for match in re.finditer(rb"/channels/(@me|[0-9]{12,24})/([0-9]{12,24})", data):
            self._routes[match.group(2).decode()] = match.group(1).decode()
        for match in re.finditer(rb"/api/v[0-9]+/channels/([0-9]{12,24})", data):
            self._routes.setdefault(match.group(1).decode(), "")

    def _collect_cached_attachment(self, route: bytes, body: bytes, path: Path, simple: bool) -> None:
        if not simple or body.lstrip().startswith((b"{", b"[")):
            return
        for raw in CDN_URL_RE.findall(route):
            try:
                url = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
            offset = path.stat().st_size - len(body)
            self._attachment_files[_attachment_url_key(url)] = (path, max(0, offset))

    def _collect_value(self, value: Any) -> None:
        if isinstance(value, dict):
            self._collect_local_route_state(value)
            self._collect_channel(value)
            message = _message_candidate(value)
            if message is not None:
                self._raw_messages[message["id"]] = message
            for child in value.values():
                self._collect_value(child)
        elif isinstance(value, list):
            for child in value:
                self._collect_value(child)

    def _collect_local_route_state(self, raw: dict[str, Any]) -> None:
        selected_guild = raw.get("selectedGuildId")
        if _snowflake(selected_guild):
            self._selected_guild_id = str(selected_guild)
        selected_channels = raw.get("selectedChannelIds")
        if isinstance(selected_channels, dict):
            for guild_id, channel_id in selected_channels.items():
                guild = _snowflake(guild_id)
                channel = _snowflake(channel_id)
                if guild and channel:
                    self._routes[channel] = guild
        history = raw.get("channelHistory")
        if isinstance(history, list):
            self._channel_history.extend(channel for channel in (_snowflake(item) for item in history) if channel)

    def _collect_local_route_hints(self, data: bytes) -> None:
        match = re.search(rb'selectedGuildId"?\s*:\s*"?([0-9]{12,24})', data)
        if match:
            self._selected_guild_id = match.group(1).decode()
        marker = data.find(b"channelHistory")
        if marker >= 0:
            window = data[marker:marker + 1200]
            self._channel_history.extend(value.decode() for value in re.findall(rb"[0-9]{12,24}", window))

    def _collect_channel(self, raw: dict[str, Any]) -> None:
        channel_id = _snowflake(raw.get("id"))
        if not channel_id or "channel_id" in raw:
            return
        if not any(key in raw for key in ("name", "type", "guild_id", "parent_id", "recipients")):
            return
        guild_id = _snowflake(raw.get("guild_id")) or self._routes.get(channel_id, "")
        channel_type = _int_value(raw.get("type"))
        recipients = raw.get("recipients")
        if not guild_id and channel_type in (1, 3):
            guild_id = DIRECT_MESSAGE_GUILD_ID
        if guild_id == DIRECT_MESSAGE_GUILD_ID and not self.source.include_dms:
            return
        previous = self._channels.get(channel_id, {})
        name = str(raw.get("name") or previous.get("name") or "").strip()
        if not name:
            name = "dm-" + channel_id[-6:] if guild_id == DIRECT_MESSAGE_GUILD_ID else "channel-" + channel_id[-6:]
        merged = {**previous, **raw, "id": channel_id, "guild_id": guild_id, "name": name,
                  "type": channel_type if channel_type is not None else previous.get("type")}
        if raw.get("parent_id"):
            merged["parent_id"] = _snowflake(raw.get("parent_id")) or previous.get("parent_id", "")
        self._channels[channel_id] = merged
        if guild_id:
            self._routes[channel_id] = guild_id

    def _rebuild_messages(self) -> None:
        messages: dict[str, MessageRecord] = {}
        for raw in self._raw_messages.values():
            record = self._to_message(raw)
            if record is not None:
                messages[record.message_id] = record
        self._messages = messages
        self.attachments.cache_files = self._attachment_files

    def _to_message(self, raw: dict[str, Any]) -> MessageRecord | None:
        message_id = _snowflake(raw.get("id"))
        channel_id = _snowflake(raw.get("channel_id"))
        if not message_id or not channel_id:
            return None
        channel = self._channels.get(channel_id, {})
        guild_id = _snowflake(raw.get("guild_id")) or str(channel.get("guild_id") or self._routes.get(channel_id) or "")
        if not guild_id:
            return None
        if guild_id == DIRECT_MESSAGE_GUILD_ID and not self.source.include_dms:
            return None
        if self.source.guild_id and guild_id not in (self.source.guild_id, DIRECT_MESSAGE_GUILD_ID):
            return None
        timestamp = _parse_timestamp(raw.get("timestamp")) or _timestamp_from_snowflake(message_id)
        if timestamp is None:
            return None
        author = raw.get("author") if isinstance(raw.get("author"), dict) else {}
        sender_id = str(author.get("id") or "")
        display = str(author.get("global_name") or author.get("display_name") or author.get("username") or sender_id or "未知成员")
        reference = raw.get("message_reference")
        message_type = "reply" if isinstance(reference, dict) and reference.get("message_id") else _message_type(raw)
        attachments = tuple(_attachment_ref(item, message_id) for item in raw.get("attachments", []) if isinstance(item, dict))
        group_name = str(channel.get("name") or "channel-" + channel_id[-6:])
        return MessageRecord(
            self.platform, self.account_id, channel_id, group_name, message_id, timestamp,
            SenderRecord(self.platform, sender_id=sender_id, display_name=display), message_type,
            str(raw.get("content") or ""), attachments,
            {"discord": raw, "guild_id": guild_id, "channel_id": channel_id, "source": "discord_desktop_cache"},
            self.source_id, datetime.now(timezone.utc),
        )

    def discover_groups(self) -> list[GroupRecord]:
        self._scan()
        groups: dict[str, GroupRecord] = {}
        for message in self._messages.values():
            channel = self._channels.get(message.group_id, {})
            guild_id = str(channel.get("guild_id") or message.raw.get("guild_id") or "")
            if not guild_id or (self.source.guild_id and guild_id not in (self.source.guild_id, DIRECT_MESSAGE_GUILD_ID)):
                continue
            parent_id = str(channel.get("parent_id") or "")
            parent = self._channels.get(parent_id, {})
            name = message.group_name
            if parent.get("name") and channel.get("type") in (10, 11, 12):
                name = f"#{parent['name']} / {name}"
            groups[message.group_id] = GroupRecord(
                self.platform, self.account_id, message.group_id, name,
                native_group_id=message.group_id,
                metadata={"guild_id": guild_id, "parent_id": parent_id,
                          "channel_type": channel.get("type"), "source": "discord_desktop_cache"},
            )
        return list(groups.values())

    def read_messages(self, group_id: str, start: datetime, end: datetime):
        self._scan()
        rows = [message for message in self._messages.values()
                if message.group_id == str(group_id) and start <= message.timestamp <= end]
        yield from sorted(rows, key=lambda item: (item.timestamp, item.message_id))

    def health(self) -> SourceHealth:
        checked = datetime.now(timezone.utc)
        if not self.desktop_path.is_dir():
            return SourceHealth(self.source_id, self.platform, "unavailable", checked, error_code="source_missing")
        try:
            self._scan()
        except ReaderError:
            return SourceHealth(self.source_id, self.platform, "unavailable", checked, error_code="read_failed")
        return SourceHealth(self.source_id, self.platform, "ok", checked, checked)

    def attachment_status(self, message):
        return self.attachments.resolve_message(message)

    def load_attachment(self, message, index=0):
        if index < 0 or index >= len(message.attachments):
            raise AttachmentUnavailable("attachment index is out of range")
        return self.materialize_attachment(message.attachments[index])

    def materialize_attachment(self, reference: dict[str, Any]) -> Path:
        if archived := self.attachments.archived_path(reference):
            return archived
        if copy := self.attachments.archived_copy(reference):
            return copy
        self._scan()
        with self._open_block_attachments([reference]) as cache:
            return self._materialize_cached(reference, cache)

    def archive_cached_attachments(self, group_id: str | None = None) -> None:
        if self.attachments.cache_dir is None:
            return
        self._scan()
        pending = [reference for message in self._messages.values()
                   if group_id is None or message.group_id == group_id
                   for reference in message.attachments if not self.attachments.archived_path(reference)]
        with self._open_block_attachments(pending) as cache:
            for reference in pending:
                try:
                    self._materialize_cached(reference, cache)
                except (AttachmentUnavailable, OSError):
                    continue

    @contextmanager
    def _open_block_attachments(self, references):
        cache = None
        exact = {_attachment_url_key(str(ref.get("url") or "")) for ref in references}
        images = {discord_attachment_path(str(ref.get("url") or ""), ref["id"])
                  for ref in references if ref.get("kind") == "image"} - {None}
        match = exact.intersection(self._block_attachment_keys) or (
            images and any(discord_attachment_path(key) in images for key in self._block_attachment_keys)
        )
        if self.attachments.cache_dir and match:
            try:
                cache = ChromiumBlockFileCache(self.snapshot_cache_dir / "block-cache")
            except Exception:
                pass
        try:
            yield cache
        finally:
            if cache is not None:
                cache.close()

    def _materialize_cached(self, reference: dict[str, Any], cache) -> Path:
        try:
            return self._materialize_exact(reference, cache)
        except (AttachmentUnavailable, OSError):
            if reference.get("kind") != "image":
                raise
        if copy := self.attachments.archived_copy(reference):
            return copy
        return self._cached_image_copy(reference, cache)

    def _cached_image_copy(self, reference: dict[str, Any], cache) -> Path:
        desired = discord_attachment_path(str(reference.get("url") or ""), reference["id"])
        if desired is not None and self.attachments.cache_dir is not None:
            for url, (path, offset) in self._attachment_files.items():
                if discord_attachment_path(url) != desired:
                    continue
                try:
                    with path.open("rb") as file:
                        file.seek(offset)
                        body = file.read(self.source.max_file_bytes + 1)
                    if len(body) <= self.source.max_file_bytes:
                        return self.attachments.save_image_copy(reference, body)
                except (AttachmentUnavailable, OSError):
                    continue
            if cache is not None:
                for url, key in self._block_attachment_keys.items():
                    if discord_attachment_path(url) != desired:
                        continue
                    try:
                        body, = cache.get_cachefile(key)
                        if body and len(body) <= self.source.max_file_bytes:
                            return self.attachments.save_image_copy(reference, body)
                    except (AttachmentUnavailable, OSError, ValueError, KeyError):
                        continue
        raise AttachmentUnavailable("本地缓存中没有可完整解码的同一附件")

    def _materialize_exact(self, reference: dict[str, Any], cache) -> Path:
        try:
            return self.attachments.materialize(reference)
        except AttachmentUnavailable:
            key = self._block_attachment_keys.get(_attachment_url_key(str(reference.get("url") or "")))
            if cache is None or key is None:
                raise
        try:
            body, = cache.get_cachefile(key)
        except Exception as exc:
            raise AttachmentUnavailable("无法读取本地附件缓存") from exc
        if body is None or len(body) > self.source.max_file_bytes:
            raise AttachmentUnavailable("本地附件缓存不可用或超过扫描大小限制")
        if body.startswith(b"\x1f\x8b") and reference.get("size") not in (None, len(body)):
            try:
                with gzip.GzipFile(fileobj=BytesIO(body)) as stream:
                    body = stream.read(self.source.max_file_bytes + 1)
            except (OSError, EOFError, zlib.error) as exc:
                raise AttachmentUnavailable("本地压缩附件缓存不完整") from exc
            if len(body) > self.source.max_file_bytes:
                raise AttachmentUnavailable("本地附件超过扫描大小限制")
        return self.attachments.materialize(reference, body=body)


def default_desktop_path() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "discord"
    if os.uname().sysname == "Darwin":
        return Path.home() / "Library" / "Application Support" / "discord"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "discord"


def _default_snapshot_cache_dir() -> Path:
    if os.name == "nt":
        return Path("D:/Cache/QQWeChatReader/discord-snapshots")
    return Path.home() / ".cache" / "qq-wechat-reader" / "discord-snapshots"


def cache_entry_parts(data: bytes) -> tuple[bytes, bytes, bool]:
    if len(data) < 8 or int.from_bytes(data[:8], "little") != 0xFCFB6D1BA7725C30:
        return data, data, False
    if len(data) < 24:
        return b"", b"", True
    size = int.from_bytes(data[12:16], "little")
    end = 24 + size
    if end > len(data):
        return b"", b"", True
    key = data[24:end]
    if key.startswith(b"1/0/_dk_") and b" " in key:
        key = key.rsplit(b" ", 1)[-1]
    else:
        key = key.removeprefix(b"1/0/")
    return key, data[end:], True


def extract_gzip_payloads(data: bytes, max_bytes: int) -> list[bytes]:
    payloads = []
    for offset in (match.start() for match in re.finditer(b"\x1f\x8b", data)):
        try:
            with gzip.GzipFile(fileobj=BytesIO(data[offset:])) as stream:
                payload = stream.read(max_bytes + 1)
        except (OSError, EOFError, zlib.error):
            continue
        if len(payload) <= max_bytes:
            payloads.append(payload)
    return payloads


def extract_json_values(data: bytes) -> list[bytes]:
    candidate = data.strip()
    if 0 < len(candidate) <= MAX_OBJECT_BYTES:
        try:
            value = json.loads(candidate)
            if isinstance(value, (dict, list)):
                return [candidate]
        except (ValueError, UnicodeDecodeError):
            pass
    values: list[bytes] = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for index, byte in enumerate(data):
        if in_string:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                in_string = False
            continue
        if byte == 34 and depth:
            in_string = True
        elif byte in (123, 91):
            if depth == 0:
                start = index
            depth += 1
        elif byte in (125, 93) and depth:
            depth -= 1
            if depth == 0 and start >= 0 and index - start + 1 <= MAX_OBJECT_BYTES:
                value = data[start:index + 1]
                try:
                    decoded = json.loads(value)
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(decoded, (dict, list)):
                    values.append(value)
                start = -1
    return values


def _message_candidate(raw: dict[str, Any]) -> dict[str, Any] | None:
    message_id = _snowflake(raw.get("id"))
    channel_id = _snowflake(raw.get("channel_id"))
    if not message_id or not channel_id:
        return None
    if not any(key in raw for key in ("author", "content", "attachments", "message_reference", "timestamp")):
        return None
    return raw


def _snowflake(value: Any) -> str:
    text = str(value or "").strip()
    return text if SNOWFLAKE_RE.fullmatch(text) else ""


def _int_value(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _timestamp_from_snowflake(value: str) -> datetime | None:
    try:
        return datetime.fromtimestamp((((int(value) >> 22) + DISCORD_EPOCH_MS) / 1000), timezone.utc)
    except (TypeError, ValueError):
        return None


def _message_type(raw: dict[str, Any]) -> str:
    value = _int_value(raw.get("type"))
    return {0: "text", 19: "thread_reply", 20: "thread_starter"}.get(value, "system" if value else "text")


def _attachment_ref(item: dict[str, Any], message_id: str) -> dict[str, Any]:
    content_type = str(item.get("content_type") or mimetypes.guess_type(str(item.get("filename") or ""))[0] or "")
    kind = "image" if content_type.startswith("image/") else "video" if content_type.startswith("video/") else "audio" if content_type.startswith("audio/") else "file"
    attachment_id = str(item.get("id") or hashlib.sha256(str(item.get("url") or message_id).encode()).hexdigest())
    return {"key": f"discord:{attachment_id}", "id": attachment_id, "kind": kind,
            "name": str(item.get("filename") or "attachment")[:200],
            "size": int(item["size"]) if item.get("size") is not None else None,
            "content_type": content_type, "url": str(item.get("url") or ""),
            "proxy_url": str(item.get("proxy_url") or ""), "remote_available": False,
            "availability": "local_cache_or_missing", "path": "", "md5": "", "message_id": message_id}


def _safe_filename(value: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(str(value)).name).strip(" .")
    return (name or "attachment")[:200]


def _is_discord_payload_key(key: str) -> bool:
    return bool(re.search(r"/api/v[0-9]+/(?:channels/[0-9]{12,24}/(?:messages|threads)|guilds/[0-9]{12,24}/(?:messages/search|threads))", key))


def _search_guild_from_route(route: str) -> str:
    match = re.search(r"/api/v[0-9]+/guilds/([0-9]{12,24})/messages/search(?:\?|$)", route)
    return match.group(1) if match else ""


def _is_discord_attachment_key(route: str) -> bool:
    return "/attachments/" in route and ("cdn.discordapp.com" in route or "media.discordapp.net" in route)


def _cdn_urls_from_route(route: str) -> list[str]:
    match = re.search(r"https?://(?:cdn\.discordapp\.com|media\.discordapp\.net)/[^\s]+", route)
    return [match.group(0)] if match else []


def _attachment_url_key(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.netloc not in {"cdn.discordapp.com", "media.discordapp.net"}:
        return url
    params = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
              if key not in {"ex", "is", "hm"}]
    return parts._replace(query=urlencode(params)).geturl()
