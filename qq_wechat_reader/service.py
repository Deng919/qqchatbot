from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .models import GroupRecord, MessageRecord, SourceHealth
from .protocol import MessageSource
from .store import MessageStore


class ReaderService:
    """Compose multiple source adapters without coupling them to a UI."""

    def __init__(self, sources: list[MessageSource], store: MessageStore | None = None):
        self.sources = {source.source_id: source for source in sources}
        self.store = store

    def discover_groups(self) -> list[GroupRecord]:
        groups: list[GroupRecord] = []
        for source in self.sources.values():
            discovered = source.discover_groups()
            groups.extend(discovered)
            if self.store:
                self.store.register_source(source, source.health())
                self.store.upsert_groups(source.source_id, discovered)
        return groups

    def health(self) -> list[SourceHealth]:
        results = [source.health() for source in self.sources.values()]
        if self.store:
            for source, health in zip(self.sources.values(), results):
                self.store.register_source(source, health)
        return results

    def read(self, source_id: str, group_id: str, start: datetime, end: datetime) -> list[MessageRecord]:
        return list(self.sources[source_id].read_messages(group_id, start, end))

    def sync(self, source_id: str, group_id: str, *, window_days: int = 30, now: datetime | None = None) -> dict:
        if self.store is None:
            raise RuntimeError("sync requires a MessageStore")
        source = self.sources[source_id]
        now = now or datetime.now(timezone.utc)
        run_id = self.store.start_run(source_id, group_id, now)
        last, _ = self.store.cursor(source_id, group_id)
        start = min(last, now) - timedelta(minutes=60) if last else now - timedelta(days=window_days)
        try:
            messages = self.read(source_id, group_id, start, now)
            inserted, skipped, latest = self.store.ingest(messages)
            self.store.set_cursor(source_id, group_id, latest)
            self.store.register_source(source, source.health())
            self.store.finish_run(run_id, status="success", inserted=inserted, skipped=skipped, finished_at=now)
            return {"source_id": source_id, "group_id": group_id, "inserted": inserted, "skipped": skipped,
                    "start": start.isoformat(), "end": now.isoformat()}
        except Exception:
            self.store.finish_run(run_id, status="failed", error_code="read_failed", finished_at=now)
            raise

    def sync_all(self, *, window_days: int = 30, now: datetime | None = None) -> list[dict]:
        results = []
        for source in self.sources.values():
            for group in source.discover_groups():
                results.append(self.sync(source.source_id, group.group_id, window_days=window_days, now=now))
        return results

