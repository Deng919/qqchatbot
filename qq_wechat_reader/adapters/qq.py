from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from ..models import GroupRecord, MessageRecord, SenderRecord, SourceHealth
from ..protocol import MessageSource, ReaderError
from ..qq import NTQQCollector


class QQReader(MessageSource):
    """Read decrypted NTQQ databases without touching the QQ process."""

    platform = "qq"

    def __init__(self, db_dir: str | Path, account_id: str | int, timezone_name: str = "Asia/Shanghai"):
        self.db_dir = Path(db_dir)
        self.timezone_name = timezone_name
        self.account_id = str(account_id)
        self.source_id = f"qq:{self.account_id}"
        self._collector = NTQQCollector(self.db_dir, int(account_id) if str(account_id).isdigit() else 0, timezone_name)
        self._groups: dict[str, GroupRecord] = {}

    def refresh(self):
        self._groups.clear()
        self._collector = NTQQCollector(self.db_dir, self._collector.qq_number, self.timezone_name)

    def group_catalog(self):
        return [GroupRecord(self.platform, self.account_id, str(group_id), name or str(group_id),
                            native_group_id=str(group_id))
                for group_id, name in self._collector.group_names().items()]

    def discover_groups(self) -> list[GroupRecord]:
        groups = []
        for item in self._collector.discover_groups():
            group = GroupRecord(
                platform=self.platform, account_id=self.account_id,
                group_id=str(item["group_id"]), name=str(item.get("name") or item["group_id"]),
                native_group_id=str(item["group_id"]),
                latest_message_at=item.get("latest_message_at"),
                message_count_30d=int(item.get("message_count_30d") or 0),
            )
            self._groups[group.group_id] = group
            groups.append(group)
        return groups

    def read_messages(self, group_id: str, start: datetime, end: datetime):
        group = self._groups.get(str(group_id))
        if group is None:
            self._groups = {item.group_id: item for item in self.group_catalog()}
            group = self._groups.get(str(group_id))
        if group is None:
            raise ReaderError(f"QQ 群不存在: {group_id}")
        for item in self._collector.collect(int(group_id), start, end):
            metadata = dict(item.content_json or {})
            sender_id = str(metadata.get("sender_uid") or item.sender_qq or "")
            nickname = str(metadata.get("sender_nickname") or "")
            card = str(metadata.get("sender_card") or "")
            remark = str(metadata.get("sender_remark") or "")
            display = card or nickname or remark or str(metadata.get("sender_name") or "") or sender_id or "未知成员"
            yield MessageRecord(
                platform=self.platform, account_id=self.account_id, group_id=str(item.group_id),
                group_name=group.name, message_id=str(item.msg_id), timestamp=item.timestamp,
                sender=SenderRecord(platform=self.platform, sender_id=sender_id,
                                    qq_number=item.sender_qq, nickname=nickname, group_card=card,
                                    remark=remark, display_name=display),
                message_type=str(item.message_type), text=str(item.text or ""),
                attachments=tuple(dict(ref) for ref in metadata.get("attachments", []) if isinstance(ref, dict)),
                raw={"content_json": metadata, "device_id": item.device_id},
                source_id=self.source_id, collected_at=item.collected_at,
            )

    def health(self) -> SourceHealth:
        checked = datetime.now(timezone.utc)
        required = ("group_info.db", "nt_msg.db")
        if not all((self.db_dir / name).is_file() for name in required):
            return SourceHealth(self.source_id, self.platform, "unavailable", checked, error_code="source_missing")
        try:
            self.discover_groups()
        except Exception:
            return SourceHealth(self.source_id, self.platform, "unavailable", checked, error_code="read_failed")
        return SourceHealth(self.source_id, self.platform, "ok", checked, checked)

