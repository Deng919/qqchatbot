from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

from ..models import GroupRecord, MessageRecord, SenderRecord, SourceHealth
from ..protocol import MessageSource, ReaderError


@dataclass(frozen=True)
class WeChatSourceConfig:
    source_id: str
    account_id: str
    group_id: str
    native_group_id: str
    group_name: str
    archive_path: Path
    expected_binding: str | None = None
    account_dir: Path | None = None
    attachment_cache_dir: Path | None = None
    wxid: str = ""
    image_key: str | bytes | None = None
    xor_key: int | None = None
    cfg_dword: int | None = None


_MEDIA = {3: ("image", "file", "[图片：内容未读取]"), 34: ("audio", "file", "[语音：内容未读取]"),
          43: ("video", "file", "[视频：内容未读取]"), 47: ("sticker", "unknown", "[表情：内容未读取]")}


class WeChatArchiveReader(MessageSource):
    """Read a read-only archive produced by the independent WeChat collector."""

    platform = "wechat"

    def __init__(self, source: WeChatSourceConfig):
        self.source = source
        self.source_id = source.source_id
        self.account_id = source.account_id

    def _open(self):
        path = self.source.archive_path.resolve()
        if not path.is_file():
            raise ReaderError("微信归档不存在")
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        row = db.execute("SELECT sha256 FROM binding WHERE id=1").fetchone()
        if not row or not row[0] or (self.source.expected_binding and row[0] != self.source.expected_binding):
            db.close()
            raise ReaderError("微信归档来源绑定不匹配")
        return db, str(row[0])

    def discover_groups(self) -> list[GroupRecord]:
        db, _ = self._open()
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).timestamp()
            row = db.execute("SELECT SUM(create_time>=?),MAX(create_time) FROM archive_messages WHERE platform='wechat' AND group_id=?",
                             (cutoff, self.source.native_group_id)).fetchone()
            latest = datetime.fromtimestamp(row[1], timezone.utc) if row[1] else None
            return [GroupRecord(platform=self.platform, account_id=self.account_id, group_id=self.source.group_id,
                                name=self.source.group_name, native_group_id=self.source.native_group_id,
                                latest_message_at=latest, message_count_30d=row[0] or 0)]
        finally:
            db.close()

    def read_messages(self, group_id: str, start: datetime, end: datetime):
        if str(group_id) != self.source.group_id:
            raise ReaderError("微信群标识不匹配")
        db, binding = self._open()
        try:
            names = {}
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_sender_names'").fetchone():
                names = {r["sender_id"]: str(r["display_name"]).strip() for r in db.execute(
                    "SELECT sender_id,display_name FROM archive_sender_names WHERE group_id=?", (self.source.native_group_id,))
                    if isinstance(r["display_name"], str) and r["display_name"].strip()}
            rows = db.execute("""SELECT * FROM archive_messages WHERE platform='wechat' AND group_id=?
                AND create_time>=? AND create_time<=? ORDER BY create_time,sort_seq,shard,local_id""",
                (self.source.native_group_id, start.timestamp(), end.timestamp()))
            for row in rows:
                identity = [binding, self.source.native_group_id, row["shard"], row["local_id"]]
                digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
                try: raw = json.loads(row["raw_json"])
                except (TypeError, ValueError): raw = {}
                raw_type = raw.get("rawlocal_type", 0) if isinstance(raw, dict) else 0
                kind, text = _content(row["content"], raw_type, row["sender_id"])
                sender_id = str(row["sender_id"] or "")
                display = names.get(row["sender_id"]) or sender_id or "未知成员"
                provenance = {"group_id": self.source.native_group_id, "sender_id": row["sender_id"],
                              "shard": row["shard"], "local_id": row["local_id"], "server_id": row["server_id"]}
                if isinstance(raw_type, int) and raw_type & 0xffffffff in _MEDIA:
                    provenance["media_type"] = _MEDIA[raw_type & 0xffffffff][0]
                attachments = _wechat_attachment_refs(row["content"], raw_type, kind,
                                                      self.source.native_group_id)
                yield MessageRecord(platform=self.platform, account_id=self.account_id,
                    group_id=self.source.group_id, group_name=self.source.group_name, message_id="wx-" + digest,
                    timestamp=datetime.fromtimestamp(row["create_time"], timezone.utc),
                    sender=SenderRecord(platform=self.platform, sender_id=sender_id, display_name=display),
                    message_type=kind, text=text, attachments=tuple(attachments),
                    raw={"wechat": provenance, "raw_type": raw_type},
                    source_id=self.source_id, collected_at=datetime.now(timezone.utc))
        finally:
            db.close()

    def health(self) -> SourceHealth:
        checked = datetime.now(timezone.utc)
        try:
            self._open()[0].close()
        except ReaderError:
            return SourceHealth(self.source_id, self.platform, "unavailable", checked, error_code="source_unavailable")
        return SourceHealth(self.source_id, self.platform, "ok", checked, checked)


def _is_media_protocol(content, media_type, sender_id=None):
    if not isinstance(content, str) or len(content) > 2 * 1024 * 1024: return False
    position = content.find("<")
    if position < 0: return False
    prefix, xml = content[:position].strip(), content[position:]
    if prefix and (not sender_id or prefix != str(sender_id) + ":"): return False
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", xml, re.I): return False
    try: root = ET.fromstring(xml)
    except ET.ParseError: return False
    tag = {"image": "img", "audio": "voicemsg", "video": "videomsg", "sticker": "emoji"}.get(media_type)
    if not tag or root.tag != "msg" or root.find(tag) is None: return False
    visible = {"transcript", "caption", "text", "desc", "description", "title", "label", "attachedtext", "translation", "transtext", "voicetrans", "content"}
    numeric = {"duration", "size", "hdsize", "stillimagetimems", "BizType", "svrid", "createtime", "media_expire_at"}
    opaque = {"secHashInfoBase64", "signature", "platform_signature", "md5", "fileid", "hdmd5", "hdfileid", "imgdatahash"}
    for node in root.iter():
        if (node.tail or "").strip(): return False
        if any(key.casefold() in visible and value.strip() for key, value in node.attrib.items()): return False
        value = (node.text or "").strip()
        if not value: continue
        if node.tag in numeric and re.fullmatch(r"-?[0-9]+", value): continue
        if node.tag in opaque and re.fullmatch(r"[A-Za-z0-9+/=:_-]+", value): continue
        return False
    return True


def _content(content, raw_type, sender_id=None):
    content = content if isinstance(content, str) else ""
    native = raw_type & 0xffffffff if isinstance(raw_type, int) else 0
    if native in _MEDIA and _is_media_protocol(content, _MEDIA[native][0], sender_id): return _MEDIA[native][1:]
    kind = {1: "text", 49: "unknown", 10000: "system"}.get(native, "unknown")
    if native == 49 and len(content) <= 2 * 1024 * 1024 and not re.search(r"<!\s*(DOCTYPE|ENTITY)", content, re.I):
        try:
            root = ET.fromstring(content[content.index("<"):])
            app = root if root.tag == "appmsg" else root.find("appmsg")
            if app is not None:
                subtype = app.findtext("type")
                fields = [app.findtext("title") or "", app.findtext("des") or ""]
                url = app.findtext("url") or ""
                if urlsplit(url).scheme.lower() in ("http", "https"): fields.append(url)
                return {"5": "link", "6": "file", "57": "reply", "19": "forward"}.get(subtype, "unknown"), "\n".join(v for v in fields if v) or "[微信卡片]"
        except (ValueError, ET.ParseError): pass
        return "unknown", "[未解析微信卡片]"
    return kind, content


def _wechat_attachment_refs(content, raw_type, kind, native_group_id=""):
    """Extract safe media metadata while leaving the bytes unloaded."""
    if not isinstance(content, str) or not isinstance(raw_type, int):
        return []
    native = raw_type & 0xffffffff
    position = content.find("<")
    if position < 0 or re.search(r"<!\s*(DOCTYPE|ENTITY)", content, re.I):
        return []
    try:
        root = ET.fromstring(content[position:])
    except ET.ParseError:
        return []
    if native == 3:
        image = root.find("img")
        if image is None:
            return []
        md5 = str(image.attrib.get("md5") or image.attrib.get("hdmd5") or "").lower()
        size = _positive_int(image.attrib.get("hdlength") or image.attrib.get("length"))
        width = _positive_int(image.attrib.get("cdnthumbwidth"))
        height = _positive_int(image.attrib.get("cdnthumbheight"))
        ref = {"key": f"image:{md5 or 'unknown'}:0", "kind": "image", "name": "图片",
               "path": "", "md5": md5, "remote_available": True,
               "availability": "remote_only", "native_group_id": native_group_id,
               "chat_id": native_group_id}
        if size is not None:
            ref["size"] = size
        if width is not None:
            ref["width"] = width
        if height is not None:
            ref["height"] = height
        return [ref]
    if native != 49 or kind != "file":
        return []
    app = root if root.tag == "appmsg" else root.find("appmsg")
    if app is None:
        return []
    attach = app.find("appattach")
    if attach is None:
        return []
    name = app.findtext("title") or "文件"
    size = _positive_int(attach.findtext("totallen"))
    md5 = str(app.findtext("md5") or attach.findtext("filemd5") or attach.findtext("md5") or "").lower()
    ref = {"key": f"file:{md5 or name}:0", "kind": "file", "name": name[:200],
           "path": "", "md5": md5, "remote_available": True,
           "availability": "remote_only", "native_group_id": native_group_id,
           "chat_id": native_group_id}
    if size is not None:
        ref["size"] = size
    return [ref]


def _positive_int(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None

