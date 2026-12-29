from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time

from .cli import load_settings, open_service


def status_path(settings: dict) -> Path:
    return Path(settings["store_path"]).with_name("collection-status.json")


def run(settings: dict, *, once: bool = False, stop_event: threading.Event | None = None) -> int:
    stop_event = stop_event or threading.Event()
    cycles = 0
    with open_service(settings) as service:
        while not stop_event.is_set():
            results = service.sync_all(window_days=int(settings.get("window_days", 30)))
            target = status_path(settings)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "source": results,
            }, ensure_ascii=False), encoding="utf-8")
            cycles += 1
            if once or stop_event.wait(max(1, int(settings.get("interval_seconds", 60)))):
                break
    return cycles


def run_config(path: Path, *, once: bool = False) -> int:
    return run(load_settings(path), once=once)
