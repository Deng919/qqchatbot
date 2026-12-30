from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit


class AttachmentUnavailable(RuntimeError):
    pass


def discord_attachment_path(url: str, attachment_id: str | None = None) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc not in {"cdn.discordapp.com", "media.discordapp.net"}:
        return None
    segments = parts.path.split("/", 4)
    if (len(segments) == 5 and segments[1] == "attachments" and segments[2].isascii()
            and segments[2].isdecimal() and segments[3].isascii() and segments[3].isdecimal()
            and (attachment_id is None or segments[3] == attachment_id) and segments[4]):
        return parts.path
    return None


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
