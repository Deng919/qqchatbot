"""Run the installed independent reader from a windowless scheduled task."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    if not (root / "qq_wechat_reader").is_dir():
        root = root.parent
    sys.path.insert(0, str(root))
    from qq_wechat_reader.cli import load_settings, open_service
    from qq_wechat_reader.runtime import UnifiedArchiveRuntime

    settings = load_settings(args.config)
    status = Path(settings["store_path"]).with_name("collection-status.json")

    def record(results):
        payload = {"updated_at": datetime.now(timezone.utc).isoformat(), "sources": {}}
        for item in results:
            summary = payload["sources"].setdefault(item["source_id"], {"inserted": 0, "success": 0, "failed": 0})
            summary["inserted"] += item.get("inserted", 0)
            summary["success" if item["status"] == "success" else "failed"] += 1
        staging = status.with_suffix(".tmp")
        staging.write_text(json.dumps(payload), encoding="utf-8")
        staging.replace(status)

    with open_service(settings) as service:
        runtime = UnifiedArchiveRuntime(service, interval_seconds=settings.get("interval_seconds", 600),
                                        window_days=settings.get("window_days", 30))
        runtime.run(max_cycles=1 if args.once else None, on_cycle=record)


if __name__ == "__main__":
    main()
