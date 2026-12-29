from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from collections.abc import Iterable

from .models import GroupRecord, MessageRecord, SourceHealth


class ReaderError(RuntimeError):
    """A source could not be read completely or safely."""


class MessageSource(ABC):
    """Common contract implemented by the platform source adapters."""

    source_id: str
    platform: str
    account_id: str

    @abstractmethod
    def discover_groups(self) -> list[GroupRecord]:
        raise NotImplementedError

    @abstractmethod
    def read_messages(
        self, group_id: str, start: datetime, end: datetime
    ) -> Iterable[MessageRecord]:
        raise NotImplementedError

    @abstractmethod
    def health(self) -> SourceHealth:
        raise NotImplementedError

