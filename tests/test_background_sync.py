import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from qq_digest import background_sync as worker, sync
from qq_digest.archive import Archive
from qq_digest.features import FeatureService
from qq_digest.models import GroupConfig
from qq_digest.storage_files import StorageBusy, activity_lock


@pytest.fixture
def installation(tmp_path, monkeypatch):
    path = tmp_path / 'config' / 'config.yaml'
    path.parent.mkdir()
    path.write_text(json.dumps({
        'security': {'web_password_hash': 'x' * 32}, 'ai': {'model': 'test'},
        'ntqq': {'enabled': True, 'db_dir': 'synthetic'},
        'collection': {'interval_minutes': 7},
    }), encoding='utf-8')
    config = worker.load_config(path)
    archive = Archive.open(config.archive_path)
    archive.upsert_groups([GroupConfig(group_id=1, name='合成群')])
    calls = []
    monkeypatch.setattr(sync, 'run_message_sync', lambda *, config: calls.append(config.archive_path))
    try:
        yield archive, calls
    finally:
        archive.close()


def test_worker_observes_shared_jobs_and_interval(installation, tmp_path):
    archive, calls = installation
    job = archive.start_job('message_sync')
    worker.collect_if_due(tmp_path)
    archive.finish_job(job, 'success')
    worker.collect_if_due(tmp_path)
    assert not calls
    before = datetime.now(timezone.utc) - timedelta(minutes=8)
    with archive.transaction():
        archive.connection.execute('UPDATE jobs SET started_at=? WHERE job_id=?', (before.isoformat(), job))
    worker.collect_if_due(tmp_path)
    assert calls == [tmp_path / 'archive' / 'archive.sqlite']


def test_paused_and_empty_sources_never_collect(installation, tmp_path):
    archive, calls = installation
    features = FeatureService(archive)
    features.update({'auto_collection': False}, features.snapshot()['revision'])
    worker.collect_if_due(tmp_path)
    features.update({'auto_collection': True}, features.snapshot()['revision'])
    path = tmp_path / 'config' / 'config.yaml'
    data = json.loads(path.read_text())
    for override in [{'first_use': {'active': True}}, {'collection': {'enabled': False}},
                     {'ntqq': {'enabled': False}}]:
        path.write_text(json.dumps(data | override), encoding='utf-8')
        worker.collect_if_due(tmp_path)
    path.write_text(json.dumps(data), encoding='utf-8')
    archive.upsert_groups([GroupConfig(group_id=1, name='合成群', enabled=False)])
    worker.collect_if_due(tmp_path)
    assert not calls


def test_foreground_lock_defers_until_released(installation, tmp_path):
    _, calls = installation
    with ThreadPoolExecutor(1) as pool, activity_lock(tmp_path):
        with pytest.raises(StorageBusy):
            pool.submit(worker.collect_if_due, tmp_path).result()
    assert not calls
    worker.collect_if_due(tmp_path)
    assert len(calls) == 1


def test_background_flag_skips_webview_and_server(monkeypatch):
    from qq_digest import desktop
    monkeypatch.setattr(sys, 'argv', ['QQDigestDesktop.exe', '--background-sync'])
    monkeypatch.setitem(sys.modules, 'webview', None)
    monkeypatch.setattr(worker, 'run', lambda exe: 42 if exe == Path(sys.executable).resolve() else 1)
    assert desktop.main() == 42


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows sign-in')
def test_sign_in_command_is_separate_and_rolled_back_on_failure(monkeypatch, tmp_path):
    import winreg
    from qq_digest import desktop_settings
    from contextlib import nullcontext
    exe = tmp_path / 'QQDigestDesktop.exe'
    exe.touch()
    (tmp_path / 'launcher.json').write_text('{}')
    values = {desktop_settings.RUN_NAME: ('"another.exe"', winreg.REG_SZ)}
    original = values.copy()

    def query(key, name):
        if name not in key:
            raise FileNotFoundError
        return key[name]

    monkeypatch.setattr(winreg, 'OpenKey', lambda *args: nullcontext(values))
    monkeypatch.setattr(winreg, 'CreateKeyEx', lambda *args: nullcontext(values))
    monkeypatch.setattr(winreg, 'QueryValueEx', query)
    monkeypatch.setattr(winreg, 'SetValueEx', lambda key, name, _, kind, value: key.update({name: (value, kind)}))
    monkeypatch.setattr(winreg, 'DeleteValue', lambda key, name: key.pop(name))
    launched = []
    monkeypatch.setattr(worker, 'ensure_started', launched.append)
    assert worker.set_enabled(exe, True)
    assert values[worker.RUN_NAME] == (f'"{exe}" --background-sync', winreg.REG_SZ)
    assert launched == [exe]
    assert not worker.set_enabled(exe, False)
    assert values == original

    def fail(executable):
        raise OSError

    monkeypatch.setattr(worker, 'ensure_started', fail)
    with pytest.raises(OSError):
        worker.set_enabled(exe, True)
    assert values == original


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows named event')
def test_duplicate_worker_exits_and_disabled_worker_stops(tmp_path, monkeypatch):
    exe = tmp_path / 'QQDigestDesktop.exe'
    checks = iter([True, False])
    monkeypatch.setattr(worker, 'registered', lambda path: next(checks))
    calls = []

    def collect(directory):
        assert worker.running(exe)
        assert worker.run(exe) == 0
        calls.append(directory)

    monkeypatch.setattr(worker, 'collect_if_due', collect)
    monkeypatch.setattr(worker.time, 'sleep', lambda seconds: None)
    assert worker.run(exe) == 0
    assert calls == [tmp_path] and not worker.running(exe)


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows update entries')
@pytest.mark.parametrize('protocol', [1, 2])
def test_version_switch_never_starts_legacy_window(tmp_path, monkeypatch, protocol):
    from win32com.shell import shell
    from qq_digest import desktop_settings
    from qq_digest.desktop_update_worker import WindowsRuntime

    old, new = tmp_path / 'old', tmp_path / 'new'
    transaction = {'source': {'path': str(old)}, 'target': {'path': str(new), 'worker_protocol': protocol}}
    monkeypatch.setattr(shell, 'SHGetFolderPath', lambda *args: str(tmp_path))
    monkeypatch.setattr(desktop_settings, 'auto_start_enabled', lambda path: False)
    monkeypatch.setattr(worker, 'registered', lambda exe: exe.parent == old)
    calls = []
    monkeypatch.setattr(worker, 'set_enabled', lambda exe, value: calls.append((exe.parent, value)))
    WindowsRuntime.switch_entries(None, transaction, transaction['target'])
    assert calls == ([(new, True)] if protocol >= 2 else [(old, False)])


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows worker loop')
def test_timer_runs_once_per_interval_without_window(installation, tmp_path, monkeypatch):
    archive, _ = installation
    path = tmp_path / 'config' / 'config.yaml'
    data = json.loads(path.read_text())
    data['collection']['interval_minutes'] = 10
    path.write_text(json.dumps(data), encoding='utf-8')
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    elapsed = 0
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (start + timedelta(seconds=elapsed)).astimezone(tz)

    def sleep(delay):
        nonlocal elapsed
        elapsed += delay

    def collect(*, config):
        calls.append(elapsed)
        archive.finish_job(archive.start_job('message_sync'), 'success')

    monkeypatch.setattr(worker, 'datetime', Clock)
    monkeypatch.setattr('qq_digest.archive.datetime', Clock)
    monkeypatch.setattr(worker.time, 'sleep', sleep)
    monkeypatch.setattr(worker, 'registered', lambda exe: elapsed <= 1250)
    monkeypatch.setattr(sync, 'run_message_sync', collect)
    assert worker.run(tmp_path / 'QQDigestDesktop.exe') == 0
    assert calls == [0, 600, 1200]
