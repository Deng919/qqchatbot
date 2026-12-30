from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from collections.abc import Iterable

from .models import GroupRecord, MessageRecord, SourceHealth


class ReaderError(RuntimeError):
    """A local Discord source could not be read safely."""


class MessageSource(ABC):
    source_id: str
    platform: str
    account_id: str

    @abstractmethod
    def discover_groups(self) -> list[GroupRecord]:
        raise NotImplementedError

    @abstractmethod
    def read_messages(self, group_id: str, start: datetime, end: datetime) -> Iterable[MessageRecord]:
        raise NotImplementedError

    @abstractmethod
    def health(self) -> SourceHealth:
        raise NotImplementedError

    def archive_cached_attachments(self, group_id: str | None = None) -> None:
        """Keep attachment bytes when the source supports local attachment archives."""
