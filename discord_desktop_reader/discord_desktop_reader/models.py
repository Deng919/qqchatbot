from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class SenderRecord:
    platform: str
    sender_id: str = ""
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
    message_type: str = "text"
    text: str = ""
    attachments: tuple[dict[str, Any], ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)
    source_id: str = ""
    collected_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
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
