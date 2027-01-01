"""Run the independent archive importer used by CLI and Windows tasks."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from typing import Callable

from .cli import load_settings, open_service
from .pipeline_lock import pipeline_lock
from .runtime import UnifiedArchiveRuntime
from .qq_snapshot import snapshot


def status_path(settings: dict) -> Path:
    return Path(settings["store_path"]).with_name("collection-status.json")


def record_status(settings: dict, results: list[dict]) -> None:
    payload = {"updated_at": datetime.now(timezone.utc).isoformat(), "sources": {}}
    for item in results:
        summary = payload["sources"].setdefault(
            item["source_id"], {"inserted": 0, "success": 0, "failed": 0, "errors": [],
                                 "failed_groups": []},
        )
        summary["inserted"] += item.get("inserted", 0)
        summary["success" if item["status"] == "success" else "failed"] += 1
        if item.get("error_code"):
            summary["errors"].append(item["error_code"])
        if item.get("status") != "success" and item.get("group_id"):
            summary["failed_groups"].append({
                "group_id": str(item["group_id"]),
                "name": str(item.get("group_name") or ""),
                "error_code": str(item.get("error_code") or "sync_failed"),
            })
    target = status_path(settings)
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_suffix(".tmp")
    staging.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    staging.replace(target)


@contextmanager
def import_sources(settings, service, timeout):
    # Serialize archive writers independently of the upstream file publisher.
    original = service.sources
    has_qq = any(src.platform == "qq" for src in original.values())
    lock = settings
    if has_qq:
        lock = {**settings, "pipeline_lock_path": str(Path(settings["store_path"]).with_suffix(".import.lock"))}
    with pipeline_lock(lock, timeout=timeout), ExitStack() as stack:
        publisher_locked = not has_qq

        def lock_publisher():
            nonlocal publisher_locked
            if not publisher_locked:
                stack.enter_context(pipeline_lock(settings, timeout=timeout))
                publisher_locked = True

        try:
            service.sources = {key: stack.enter_context(snapshot(settings, src, fallback=lock_publisher))
                               for key, src in original.items()}
            yield
        finally:
            service.sources = original


def run(settings: dict, *, once: bool = False, stop_event: threading.Event | None = None,
        on_cycle: Callable[[list[dict]], None] | None = None) -> int:
    """Run synchronized source reads and write one status file for every cycle."""
    stop_event = stop_event or threading.Event()
    with open_service(settings) as service:
        runtime = UnifiedArchiveRuntime(
            service,
            interval_seconds=settings.get("interval_seconds", 600),
            window_days=settings.get("window_days", 30),
        )
        cycles = 0
        while not stop_event.is_set():
            try:
                timeout = max(1, float(settings.get("pipeline_lock_timeout_seconds", 180)))
                with import_sources(settings, service, timeout):
                    results = runtime.collect_once()
            except TimeoutError:
                results = [
                    {"source_id": source_id, "status": "failed", "inserted": 0,
                     "error_code": "pipeline_busy"}
                    for source_id in service.sources
                ]
            record_status(settings, results)
            cycles += 1
            if on_cycle is not None:
                on_cycle(results)
            if once or stop_event.wait(runtime.interval_seconds):
                break
        return cycles


def run_config(config_path: Path, *, once: bool = False,
               on_cycle: Callable[[list[dict]], None] | None = None) -> int:
    return run(load_settings(config_path), once=once, on_cycle=on_cycle)
