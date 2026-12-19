"""Windows sign-in worker for message collection only, independent of the desktop window."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from .config import load_config
from .storage_files import activity_lock, StorageBusy

RUN_NAME = 'QQDigestMessageSync'
ARGUMENT = '--background-sync'
POLL_SECONDS = 20


def _command(executable):
    return f'"{Path(executable).resolve()}" {ARGUMENT}'


def registered(executable):
    if sys.platform != 'win32':
        return False
    import winreg
    from .desktop_settings import RUN_KEY
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, kind = winreg.QueryValueEx(key, RUN_NAME)
        return kind == winreg.REG_SZ and value == _command(executable)
    except FileNotFoundError:
        return False


def _event_name(executable):
    stamp = hashlib.sha256(str(Path(executable).resolve()).casefold().encode()).hexdigest()
    return 'Local\\QQDigestMessageSync-' + stamp


def running(executable):
    if sys.platform != 'win32':
        return False
    import pywintypes
    import win32event
    try:
        event = win32event.OpenEvent(0x100000, False, _event_name(executable))
    except pywintypes.error:
        return False
    event.Close()
    return True


def ensure_started(executable):
    if registered(executable) and not running(executable):
        subprocess.Popen([str(executable), ARGUMENT], cwd=executable.parent,
                         creationflags=subprocess.CREATE_NO_WINDOW,
                         env={**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'},
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def set_enabled(executable, enabled):
    import winreg
    from .desktop_settings import RUN_KEY
    executable = Path(executable).resolve()
    if (executable.name.lower() != 'qqdigestdesktop.exe' or not executable.is_file()
            or not (executable.parent / 'launcher.json').is_file()):
        raise ValueError('后台更新需要已安装的桌面版')
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
        if enabled:
            try:
                previous = winreg.QueryValueEx(key, RUN_NAME)
            except FileNotFoundError:
                previous = None
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, _command(executable))
            try:
                ensure_started(executable)
            except OSError:
                if previous is None:
                    winreg.DeleteValue(key, RUN_NAME)
                else:
                    winreg.SetValueEx(key, RUN_NAME, 0, previous[1], previous[0])
                raise
        elif registered(executable):
            winreg.DeleteValue(key, RUN_NAME)
    return registered(executable)


def latest_sync(connection):
    return connection.execute(
        "SELECT status,started_at,finished_at,error FROM jobs "
        "WHERE job_type='message_sync' ORDER BY job_id DESC LIMIT 1"
    ).fetchone()


def due(connection, config):
    row = latest_sync(connection)
    return row is None or not is_recent(row, config)


def is_recent(row, config):
    started = datetime.fromisoformat(row['started_at'])
    elapsed = (datetime.now(timezone.utc) - started.astimezone(timezone.utc)).total_seconds()
    return 0 <= elapsed < config.collection.interval_minutes * 60


def collect_if_due(install_dir):
    """Reopen the active storage each tick. No persistent database or HTTP server."""
    from .archive import Archive
    from .desktop import resolve_config_path
    from .features import FeatureService
    from .first_use import setup_in_progress
    from .sync import run_message_sync

    path = resolve_config_path(install_dir)
    root = path.parent.parent if path.parent.name == 'config' else path.parent
    with activity_lock(root):
        # A migration or settings save may have completed while acquiring the lease.
        if resolve_config_path(install_dir) != path:
            return
        config = load_config(path, create_dirs=False)
        if (not config.collection.enabled or setup_in_progress(config)
                or not (config.ntqq.enabled or config.wechat_sources)
                or not config.archive_path.is_file()):
            return
        with closing(sqlite3.connect(config.archive_path.as_uri() + '?mode=ro', uri=True)) as db:
            archive = Archive(db, initialize=False)
            if (not FeatureService(archive).enabled('auto_collection') or not due(db, config)
                    or not db.execute('SELECT 1 FROM groups WHERE enabled=1 LIMIT 1').fetchone()):
                return
        return run_message_sync(config=config)


def run(executable):
    import win32api
    import win32event
    import winerror

    event = win32event.CreateEvent(None, True, False, _event_name(executable))
    try:
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            return 0
        while registered(executable):
            try:
                collect_if_due(executable.parent)
            except StorageBusy:
                pass  # A backup, foreground operation or another collector owns the archive.
            except Exception:
                # The launcher or external disk may be temporarily unavailable at sign-in.
                # Collection errors are recorded by run_message_sync in the shared jobs table.
                pass
            time.sleep(POLL_SECONDS)
        return 0
    finally:
        event.Close()
