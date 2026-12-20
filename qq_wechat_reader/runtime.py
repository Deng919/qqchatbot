"""One-process collection and reading runtime for QQ and WeChat sources."""

from __future__ import annotations

from datetime import datetime, timezone
import threading
import time
from typing import Callable

from .service import ReaderService


class UnifiedArchiveRuntime:
    """Run source collection and normalized archive reads from one process.

    Source adapters remain responsible for reading their platform's local
    source.  This runtime performs the incremental sync into ``MessageStore``
    and exposes the same ``ReaderService`` for subsequent reads.  It is safe to
    embed in a desktop worker or run through the standalone CLI.
    """

    def __init__(self, service: ReaderService, *, interval_seconds: int = 600,
                 window_days: int = 30):
        if service.store is None:
            raise ValueError("UnifiedArchiveRuntime requires a MessageStore")
        self.service = service
        self.interval_seconds = max(1, int(interval_seconds))
        self.window_days = max(1, int(window_days))

    def collect_once(self, *, now: datetime | None = None) -> list[dict]:
        """Collect all configured sources into the normalized local store."""
        current = now or datetime.now(timezone.utc)
        return self.service.sync_all(window_days=self.window_days, now=current)

    # ``sync_once`` is kept as an explicit alias for callers that already use
    # the ReaderService naming.
    sync_once = collect_once

    def run(self, *, stop_event: threading.Event | None = None,
            max_cycles: int | None = None,
            on_cycle: Callable[[list[dict]], None] | None = None) -> int:
        """Collect repeatedly until stopped and return completed cycle count."""
        stop_event = stop_event or threading.Event()
        cycles = 0
        while not stop_event.is_set() and (max_cycles is None or cycles < max_cycles):
            result = self.collect_once()
            cycles += 1
            if on_cycle is not None:
                on_cycle(result)
            if stop_event.wait(self.interval_seconds):
                break
        return cycles
