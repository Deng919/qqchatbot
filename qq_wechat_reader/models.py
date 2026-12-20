from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class SenderRecord:
    """A platform-scoped sender identity.

    The identifiers are kept separate from display names. A name is never used
    as an identity key and QQ and WeChat identities are never merged.
    """

    platform: str
    sender_id: str = ""
    qq_number: int | None = None
    nickname: str = ""
    group_card: str = ""
    remark: str = ""
    display_name: str = ""


@dataclass(frozen=True)
class GroupRecord:
    platform: str
    account_id: str
    group_id: str
    name: str
    native_group_id: str = ""
    latest_message_at: datetime | None = None
    message_count_30d: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MessageRecord:
    platform: str
    account_id: str
    group_id: str
    group_name: str
    message_id: str
    timestamp: datetime
    sender: SenderRecord
    message_type: str = "unknown"
    text: str = ""
    attachments: tuple[dict[str, Any], ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)
    source_id: str = ""
    collected_at: datetime | None = None

    @property
    def dedupe_key(self) -> str:
        return ":".join((self.platform, self.account_id, self.group_id, self.message_id))

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["sender"] = asdict(self.sender)
        value["attachments"] = [dict(item) for item in self.attachments]
        for key in ("timestamp", "collected_at"):
            if value[key] is not None:
                value[key] = value[key].isoformat()
        return value


@dataclass(frozen=True)
class SourceHealth:
    source_id: str
    platform: str
    state: str
    checked_at: datetime
    last_success_at: datetime | None = None
    error_code: str = ""

