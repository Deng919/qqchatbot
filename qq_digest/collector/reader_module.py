"""QQ Digest adapter for the standalone qq_wechat_reader package."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json

from ..models import NormalizedMessage
from .base import Collector
from qq_wechat_reader.adapters import QQReader, WeChatSourceConfig
from qq_wechat_reader.wechat_reader import WeChatReader


class ReaderModuleCollector(Collector):
    """Adapt standalone source records to QQ Digest's legacy collector shape."""

    def __init__(self, config):
        self.sources = []
        if config.ntqq.enabled and config.ntqq.db_dir:
            self.sources.append(QQReader(config.ntqq.db_dir, config.ntqq.qq_number, config.ntqq.timezone))
        for source in getattr(config, "wechat_sources", ()):
            self.sources.append(WeChatReader(WeChatSourceConfig(
                source_id=f"wechat:{source.source_key}", account_id=source.source_key,
                group_id=str(source.group_id), native_group_id=source.native_group_id,
                group_name=source.name, archive_path=source.archive_path,
            )))
        self._groups = {}
        self._errors = {}

    def discover_groups(self):
        result = []
        self._groups.clear()
        self._errors.clear()
        for source in self.sources:
            try:
                groups = source.discover_groups()
            except Exception as exc:
                self._errors[source.source_id] = str(exc)
                continue
            for group in groups:
                group_id = int(group.group_id)
                self._groups[group_id] = (source, group)
                result.append({
                    "group_id": group_id, "name": group.name,
                    "latest_message_at": group.latest_message_at,
                    "message_count_30d": group.message_count_30d,
                })
        return result

    def collect(self, group_id: int, start: datetime, end: datetime):
        if group_id not in self._groups:
            self.discover_groups()
        source_group = self._groups.get(group_id)
        if source_group is None:
            raise RuntimeError(f"消息来源未配置: {group_id}")
        source, _group = source_group
        if source.source_id in self._errors:
            raise RuntimeError(self._errors[source.source_id])
        for record in source.read_messages(str(group_id), start, end):
            metadata = dict(record.raw.get("content_json") or {})
            metadata.setdefault("platform", record.platform)
            metadata.setdefault("source_account", record.account_id)
            metadata.setdefault("sender_uid", record.sender.sender_id)
            if record.sender.display_name:
                metadata.setdefault("sender_name", record.sender.display_name)
            if record.sender.nickname:
                metadata.setdefault("sender_nickname", record.sender.nickname)
            if record.sender.group_card:
                metadata.setdefault("sender_card", record.sender.group_card)
            if record.sender.remark:
                metadata.setdefault("sender_remark", record.sender.remark)
            if record.platform == "wechat" and record.raw.get("wechat"):
                metadata["wechat"] = record.raw["wechat"]
            if record.attachments:
                metadata.setdefault("attachments", [dict(item) for item in record.attachments])
            raw_digest = hashlib.sha256(json.dumps({
                "source_id": record.source_id, "message_id": record.message_id, "raw": record.raw,
            }, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            yield NormalizedMessage(
                msg_id=record.message_id, group_id=int(record.group_id),
                sender_qq=record.sender.qq_number, timestamp=record.timestamp,
                message_type=record.message_type, text=record.text, content_json=metadata,
                raw_digest=raw_digest, source_id=record.source_id,
                device_id=f"reader-module:{record.platform}",
                collected_at=record.collected_at or datetime.now(timezone.utc),
            )

