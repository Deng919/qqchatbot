"""Cross-process lock between snapshot refresh and archive import.

On Windows a SQLite reader holds the snapshot database open while a refresh
tries to os.replace it, which fails with PermissionError.  Both loops take this
exclusive lease for their whole critical section so the two never overlap.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import time


def pipeline_lock_path(settings: dict) -> Path:
    if settings.get("pipeline_lock_path"):
        return Path(settings["pipeline_lock_path"])
    return Path(settings["store_path"]).with_name("collection.lock")


@contextmanager
def pipeline_lock(settings: dict, *, timeout: float | None = None):
    path = pipeline_lock_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        deadline = time.monotonic() + timeout if timeout is not None else None
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("采集来源正在刷新")
                time.sleep(0.2)
        try:
            yield
        finally:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
