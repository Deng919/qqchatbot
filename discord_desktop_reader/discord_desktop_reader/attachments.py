from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class AttachmentUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class AttachmentResolution:
    status: str
    path: str = ""
    size: int | None = None
    sha256: str = ""
    mime_type: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "path": self.path,
            "size": self.size,
            "sha256": self.sha256,
            "mime_type": self.mime_type,
            "reason": self.reason,
        }
