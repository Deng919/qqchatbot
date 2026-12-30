from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from .dht import import_dht
from .models import GroupRecord, MessageRecord, SourceHealth
from .protocol import MessageSource, ReaderError
from .store import MessageStore


class ReaderService:
    """Coordinate local Discord discovery, incremental sync and archive writes."""

    def __init__(self, sources: list[MessageSource], store: MessageStore | None = None,
                 *, dht_database: Path | None = None):
        self.sources = {source.source_id: source for source in sources}
        if len(self.sources) != len(sources):
            raise ValueError("source_id must be unique")
        self.store = store
        self.dht_database = dht_database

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

    def sync(self, source_id: str, group_id: str, *, window_days: int = 30,
             now: datetime | None = None) -> dict:
        if self.store is None:
            raise RuntimeError("sync requires a MessageStore")
        source = self.sources[source_id]
        refresh = getattr(source, "refresh", None)
        try:
            if callable(refresh):
                refresh()
            groups = {group.group_id: group for group in source.discover_groups()}
        except ReaderError:
            if self.dht_database is None:
                raise
            groups = {}
        if group_id not in groups:
            dht = self._sync_dht(source, group_id)
            if dht is not None and (dht.get("groups") or dht["status"] == "failed"):
                return dht
            raise ValueError("该频道或帖子不在当前缓存目录中")
        self.store.register_source(source, source.health())
        self.store.upsert_groups(source_id, groups.values())
        current = now or datetime.now(timezone.utc)
        last, _ = self.store.cursor(source_id, group_id)
        start = min(last, current) - timedelta(minutes=60) if last else current - timedelta(days=window_days)
        run_id = self.store.start_run(source_id, group_id, current)
        try:
            inserted, skipped, latest = self.store.ingest(source.read_messages(group_id, start, current))
            self.store.set_cursor(source_id, group_id, latest)
            source.archive_cached_attachments(group_id)
            self.store.finish_run(run_id, status="success", inserted=inserted, skipped=skipped, finished_at=current)
        except Exception:
            self.store.finish_run(run_id, status="failed", error_code="read_failed", finished_at=current)
            raise
        result = {"source_id": source_id, "group_id": group_id, "status": "success",
                  "inserted": inserted, "skipped": skipped,
                  "start": start.isoformat(), "end": current.isoformat()}
        if dht := self._sync_dht(source, group_id):
            result["dht"] = dht
            result["inserted"] += dht.get("inserted", 0)
        return result

    def sync_all(self, *, window_days: int = 30, now: datetime | None = None) -> list[dict]:
        if self.store is None:
            raise RuntimeError("sync requires a MessageStore")
        current = now or datetime.now(timezone.utc)
        results: list[dict] = []
        for source in self.sources.values():
            try:
                refresh = getattr(source, "refresh", None)
                if callable(refresh):
                    refresh()
                groups = source.discover_groups()
                self.store.register_source(source, source.health())
                self.store.upsert_groups(source.source_id, groups)
            except Exception:
                results.append({"source_id": source.source_id, "status": "unavailable"})
            else:
                for group in groups:
                    try:
                        results.append(self._sync_group(source, group, window_days, current))
                    except Exception:
                        results.append({"source_id": source.source_id, "group_id": group.group_id, "status": "failed"})
                source.archive_cached_attachments()
            if dht := self._sync_dht(source):
                results.append(dht)
        return results

    def _sync_dht(self, source, group_id: str | None = None) -> dict | None:
        if self.dht_database is None:
            return None
        result = {"source_id": source.source_id, "input": "dht", "inserted": 0}
        if not self.dht_database.is_file():
            return {**result, "status": "waiting", "error_code": "dht_database_missing"}
        try:
            return import_dht(self.dht_database, source, self.store, group_id)
        except (sqlite3.Error, OSError) as exc:
            return {**result, "status": "failed", "error_code": getattr(exc, "sqlite_errorname", "dht_read_failed")}

    def _sync_group(self, source, group, window_days, now):
        last, _ = self.store.cursor(source.source_id, group.group_id)
        start = min(last, now) - timedelta(minutes=60) if last else now - timedelta(days=window_days)
        run_id = self.store.start_run(source.source_id, group.group_id, now)
        try:
            inserted, skipped, latest = self.store.ingest(source.read_messages(group.group_id, start, now))
            self.store.set_cursor(source.source_id, group.group_id, latest)
            self.store.finish_run(run_id, status="success", inserted=inserted, skipped=skipped, finished_at=now)
            return {"source_id": source.source_id, "group_id": group.group_id, "status": "success",
                    "inserted": inserted, "skipped": skipped}
        except Exception:
            self.store.finish_run(run_id, status="failed", error_code="read_failed", finished_at=now)
            raise
