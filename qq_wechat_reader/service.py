from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .models import GroupRecord, MessageRecord, SourceHealth
from .protocol import MessageSource, ReaderError
from .store import MessageStore, enrolled_group_ids, excluded_group_ids


def group_catalog(source):
    """Return known groups for enrollment without reading message content."""
    if source.platform == "qq":
        if not (source.db_dir / "group_info.db").is_file():
            raise ReaderError("QQ 群目录尚未就绪")
        return source.group_catalog()
    return source.discover_groups()


class ReaderService:
    """Compose multiple source adapters without coupling them to a UI."""

    def __init__(self, sources: list[MessageSource], store: MessageStore | None = None, groups=None):
        self.sources = {source.source_id: source for source in sources}
        if len(self.sources) != len(sources):
            raise ValueError("source_id must be unique")
        self.store = store
        self.groups = groups or {}

    def group_scope(self, source, db=None):
        allowed = self.groups.get(source.source_id)
        if db is None and self.store is not None:
            db = self.store.connection
        if db is None:
            return allowed, frozenset()
        excluded = excluded_group_ids(db, source.source_id, source.account_id)
        if allowed is not None:
            allowed = (allowed | enrolled_group_ids(db, source.source_id, source.account_id)) - excluded
        return allowed, excluded

    def allowed_groups(self, source, db=None):
        allowed, excluded = self.group_scope(source, db)
        if allowed is None and excluded:
            return frozenset(g.group_id for g in group_catalog(source)) - excluded
        return allowed

    def remove_group(self, source_id, group_id):
        source = self.sources[source_id]
        allowed, excluded = self.group_scope(source)
        result = {"source_id": source_id, "group_id": group_id, "collection_enabled": False}
        if group_id in excluded:
            return {**result, "status": "already_disabled"}
        if allowed is None:
            known = self.store.connection.execute(
                "SELECT 1 FROM reader_groups g JOIN reader_sources s USING(source_id) "
                "WHERE g.source_id=? AND g.group_id=? AND s.account_id=?",
                (source_id, group_id, source.account_id)).fetchone()
            if not known and not any(g.group_id == group_id for g in group_catalog(source)):
                return {"status": "not_found", "source_id": source_id, "group_id": group_id}
        elif group_id not in allowed:
            return {**result, "status": "already_disabled"}
        self.store.set_group_enabled(source_id, source.account_id, group_id, False)
        return {**result, "status": "removed", "history_retained": True}

    def read_on_demand(self, source_id, group_id, start, end):
        source = self.sources.get(source_id)
        if source is None or source.platform != "qq" or not group_id:
            raise ValueError("临时查询需要准确的 QQ 来源和群号")
        if not any(g.group_id == group_id for g in group_catalog(source)):
            raise ValueError("当前 QQ 快照目录没有这个群，请核对账号与快照时间")
        return source.read_messages(group_id, start, end)

    def add_group(self, source_id, group_id):
        if self.store is None:
            raise RuntimeError("add_group requires a MessageStore")
        source = self.sources[source_id]
        group = next((item for item in group_catalog(source) if item.group_id == group_id), None)
        if group is None:
            if source.platform == "wechat":
                return {"status": "upstream_required", "source_id": source_id, "group_id": group_id,
                        "message": "此微信来源只绑定一个群。新群需先有自己的上游归档。"}
            return {"status": "not_found", "source_id": source_id, "group_id": group_id,
                    "message": "当前来源中没有这个群，请核对来源权限和群标识。"}
        allowed = self.allowed_groups(source)
        added = allowed is not None and group_id not in allowed and self.store.enroll_group(
            source_id, source.account_id, group_id,
        )
        return {"status": "added" if added else "already_enabled", "platform": source.platform,
                "source_id": source_id, "group_id": group_id, "name": group.name,
                "collection_enabled": True}

    def source_groups(self, source):
        allowed = self.allowed_groups(source)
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
        source = self.sources[source_id]
        allowed = self.allowed_groups(source)
        if allowed is not None and group_id not in allowed:
            raise ValueError("该群未加入采集范围")
        return list(source.read_messages(group_id, start, end))

    def sync(self, source_id: str, group_id: str, *, window_days: int = 30, now: datetime | None = None,
             start: datetime | None = None, end: datetime | None = None) -> dict:
        if self.store is None:
            raise RuntimeError("sync requires a MessageStore")
        source = self.sources[source_id]
        refresh = getattr(source, "refresh", None)
        if callable(refresh):
            refresh()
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
                refresh = getattr(source, "refresh", None)
                if callable(refresh):
                    refresh()
                groups = self.source_groups(source)
                health = source.health()
                self.store.register_source(source, health)
                self.store.upsert_groups(source.source_id, groups)
            except Exception:
                results.append({"source_id": source.source_id, "status": "unavailable"})
                continue
            requested = self.group_scope(source)[0] or frozenset()
            for missing_id in sorted(requested - {group.group_id for group in groups}):
                row = self.store.connection.execute(
                    "SELECT name FROM reader_groups WHERE source_id=? AND group_id=?",
                    (source.source_id, missing_id),
                ).fetchone()
                results.append({"source_id": source.source_id, "group_id": missing_id,
                                "group_name": row["name"] if row else "",
                                "status": "unavailable", "error_code": "group_not_in_catalog"})
            for group in groups:
                try:
                    results.append(self._sync(source.source_id, group.group_id, window_days, now))
                except Exception:
                    results.append({"source_id": source.source_id, "group_id": group.group_id, "status": "failed"})
        return results

