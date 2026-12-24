from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .models import GroupRecord, MessageRecord, SourceHealth
from .protocol import MessageSource
from .store import MessageStore


class ReaderService:
    """Compose multiple source adapters without coupling them to a UI."""

    def __init__(self, sources: list[MessageSource], store: MessageStore | None = None, groups=None):
        self.sources = {source.source_id: source for source in sources}
        if len(self.sources) != len(sources):
            raise ValueError("source_id must be unique")
        self.store = store
        self.groups = groups or {}

    def source_groups(self, source):
        allowed = self.groups.get(source.source_id)
        return [group for group in source.discover_groups() if allowed is None or group.group_id in allowed]

    def discover_groups(self) -> list[GroupRecord]:
        groups: list[GroupRecord] = []
        for source in self.sources.values():
            discovered = self.source_groups(source)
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
        if source_id in self.groups and group_id not in self.groups[source_id]:
            raise ValueError("该群未加入采集范围")
        return list(self.sources[source_id].read_messages(group_id, start, end))

    def sync(self, source_id: str, group_id: str, *, window_days: int = 30, now: datetime | None = None,
             start: datetime | None = None, end: datetime | None = None) -> dict:
        if self.store is None:
            raise RuntimeError("sync requires a MessageStore")
        source = self.sources[source_id]
        groups = [group for group in self.source_groups(source) if group.group_id == group_id]
        if not groups:
            raise ValueError("该群不在当前来源的采集范围内")
        self.store.register_source(source, source.health())
        self.store.upsert_groups(source_id, groups)
        return self._sync(source_id, group_id, window_days, now, start, end)

    def _sync(self, source_id, group_id, window_days, now, start=None, end=None):
        now = now or datetime.now(timezone.utc)
        bounded = start is not None
        if (start is None) != (end is None) or (bounded and start > end):
            raise ValueError("invalid explicit import window")
        run_id = self.store.start_run(source_id, group_id, now)
        last, _ = self.store.cursor(source_id, group_id)
        if not bounded:
            start = min(last, now) - timedelta(minutes=60) if last else now - timedelta(days=window_days)
            end = now
        try:
            messages = self.read(source_id, group_id, start, end)
            inserted, skipped, latest = self.store.ingest(messages)
            if not bounded:
                self.store.set_cursor(source_id, group_id, latest)
            self.store.finish_run(run_id, status="success", inserted=inserted, skipped=skipped, finished_at=now)
            return {"source_id": source_id, "group_id": group_id, "status": "success", "inserted": inserted,
                    "skipped": skipped, "start": start.isoformat(), "end": end.isoformat()}
        except Exception:
            self.store.finish_run(run_id, status="failed", error_code="read_failed", finished_at=now)
            raise

    def sync_all(self, *, window_days: int = 30, now: datetime | None = None) -> list[dict]:
        if self.store is None:
            raise RuntimeError("sync requires a MessageStore")
        results = []
        for source in self.sources.values():
            try:
                groups = self.source_groups(source)
                health = source.health()
                self.store.register_source(source, health)
                self.store.upsert_groups(source.source_id, groups)
            except Exception:
                results.append({"source_id": source.source_id, "status": "unavailable"})
                continue
            requested = self.groups.get(source.source_id, frozenset())
            for missing_id in sorted(requested - {group.group_id for group in groups}):
                results.append({"source_id": source.source_id, "group_id": missing_id, "status": "unavailable"})
            for group in groups:
                try:
                    results.append(self._sync(source.source_id, group.group_id, window_days, now))
                except Exception:
                    results.append({"source_id": source.source_id, "group_id": group.group_id, "status": "failed"})
        return results

