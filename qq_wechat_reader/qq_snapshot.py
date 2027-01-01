"""Pin published, replace-only QQ SQLite files for a short read, without copying messages."""
from contextlib import closing, contextmanager, ExitStack
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from .adapters.qq import QQReader
from .pipeline_lock import pipeline_lock


CATALOG = ("group_info.db", "profile_info.db")
MESSAGES = CATALOG + ("nt_msg.db", "group_msg_fts.db", "nt_msg_media.db", "files_in_chat.db")


def modified(path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    except OSError:
        return None


def _pin(source, root, names):
    for name in names:
        path = source.db_dir / name
        if path.is_file():
            os.link(path, root / name)
    for name in names:
        path = source.db_dir / name
        for suffix in ("-wal", "-journal"):
            sidecar = path.with_name(name + suffix)
            if sidecar.exists() and sidecar.stat().st_size:
                raise OSError("active SQLite journal")
        if path.exists() or (root / name).exists():
            if not path.samefile(root / name):
                raise OSError("snapshot changed")
    pinned = QQReader(root, source.account_id, source.timezone_name)
    pinned.source_id = source.source_id
    return pinned


@contextmanager
def snapshot(settings, source, *, catalog_only=False, timeout=3, fallback=None):
    if source.platform != "qq":
        yield source
        return
    with ExitStack() as stack:
        for _ in range(2):
            try:
                parent = Path(settings["store_path"]).resolve().parent
                if not parent.is_dir() or parent.drive != source.db_dir.resolve().drive:
                    parent = source.db_dir
                root = Path(stack.enter_context(TemporaryDirectory(prefix=".qq-read-", dir=parent)))
                reader = _pin(source, root, CATALOG if catalog_only else MESSAGES)
                break
            except OSError:
                continue
        else:
            # Never read an active WAL through an alias. Keep the old guarded path on unsupported volumes.
            if fallback is None:
                stack.enter_context(pipeline_lock(settings, timeout=timeout))
            else:
                fallback()
            reader = source
        yield reader


def nickname(source):
    path = source.db_dir / "profile_info.db"
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT [20002] FROM profile_info_v6 WHERE [1002]=? LIMIT 1",
                             (source.account_id,)).fetchone()
            return row[0].strip() if row and isinstance(row[0], str) else None
    except sqlite3.Error:
        return None
