from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any


@dataclass
class NormalizedMessage:
    """Internal common shape used by the local source adapters."""

    msg_id: str
    group_id: int | str
    sender_qq: int | None
    timestamp: datetime
    message_type: str = "unknown"
    text: str = ""
    content_json: dict[str, Any] = field(default_factory=dict)
    raw_digest: str = ""
    source_id: str = ""
    device_id: str = ""
    collected_at: datetime | None = None

    def model_copy(self, *, update: dict[str, Any] | None = None):
        return replace(self, **(update or {}))

