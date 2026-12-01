from pathlib import Path

import os
import sqlite3
import struct

import pytest

import qq_digest.refresh as refresh_module
from qq_digest.refresh import EXT_HEADER, PAGE_SIZE, _decrypt_db


def test_database_snapshot_without_wal_retries_when_source_changes(tmp_path: Path, monkeypatch):
    source = tmp_path / "source.db"
    target = tmp_path / "snapshot.db"
    source.write_bytes(b"first")
    attempts = 0

    def changing_copy(src, dst):
        nonlocal attempts
        attempts += 1
        Path(dst).write_bytes(Path(src).read_bytes())
        if attempts == 1:
            Path(src).write_bytes(b"second-version")

    monkeypatch.setattr(refresh_module.shutil, "copy2", changing_copy)

    refresh_module._copy_database_snapshot(source, target, retries=2, retry_delay=0)

    assert attempts == 2
    assert target.read_bytes() == b"second-version"


def test_database_snapshot_without_wal_raises_after_repeated_source_changes(tmp_path: Path, monkeypatch):
    source = tmp_path / "source.db"
    target = tmp_path / "snapshot.db"
    source.write_bytes(b"0")

    def changing_copy(src, dst):
        before = Path(src).stat()
        value = int(Path(src).read_text()) + 1
        Path(dst).write_text(str(value))
        Path(src).write_text(str(value))
        # Make the intended metadata change deterministic on fast Windows disks.
        os.utime(src, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))

    monkeypatch.setattr(refresh_module.shutil, "copy2", changing_copy)

    with pytest.raises(refresh_module.SnapshotError):
        refresh_module._copy_database_snapshot(source, target, retries=2, retry_delay=0)

    assert not target.exists()


def test_database_snapshot_copies_matching_wal_set(tmp_path: Path):
    source = tmp_path / "source.db"
    source_wal = tmp_path / "source.db-wal"
    target = tmp_path / "snapshot.db"
    source.write_bytes(b"database")
    source_wal.write_bytes(b"wal-data")

    refresh_module._copy_database_snapshot(source, target, retry_delay=0)

    assert target.read_bytes() == b"database"
    assert Path(str(target) + "-wal").read_bytes() == b"wal-data"


def test_encrypted_wal_applies_only_through_last_commit(tmp_path: Path, monkeypatch):
    output = tmp_path / "plain.db"
    output.write_bytes(b"A" * PAGE_SIZE + b"B" * PAGE_SIZE)
    wal = tmp_path / "encrypted.db-wal"
    header = struct.pack(">8I", 0x377F0682, 3007000, PAGE_SIZE, 0, 1, 2, 0, 0)

    def frame(page_number: int, commit_size: int, payload: bytes) -> bytes:
        return struct.pack(">6I", page_number, commit_size, 1, 2, 0, 0) + payload

    committed = b"C" * PAGE_SIZE
    uncommitted = b"D" * PAGE_SIZE
    wal.write_bytes(
        header
        + frame(2, 2, committed)
        + frame(1, 0, uncommitted)
    )
    monkeypatch.setattr(
        refresh_module,
        "_decrypt_page_image",
        lambda payload, key, page_number: payload,
    )

    applied = refresh_module._apply_encrypted_wal(wal, output, b"0" * 32)

    assert applied == 1
    assert output.read_bytes()[:PAGE_SIZE] == b"A" * PAGE_SIZE
    assert output.read_bytes()[PAGE_SIZE:] == committed


def test_failed_decryption_preserves_existing_output(tmp_path: Path):
    source = tmp_path / "encrypted.db"
    output = tmp_path / "plain.db"
    source.write_bytes(b"x" * (EXT_HEADER + PAGE_SIZE * 2))
    output.write_bytes(b"existing database")

    result = _decrypt_db(source, output, b"0" * 32)

    assert result is False
    assert output.read_bytes() == b"existing database"


def test_successful_decryption_replaces_output(tmp_path: Path, monkeypatch):
    plain_path = tmp_path / "plain-source.db"
    conn = sqlite3.connect(plain_path)
    conn.execute("PRAGMA page_size=4096")
    conn.execute("PRAGMA reserved_bytes=48")
    conn.execute("CREATE TABLE x(a)")
    conn.commit()
    conn.close()
    plain = plain_path.read_bytes()
    assert len(plain) == PAGE_SIZE * 2

    source = tmp_path / "encrypted.db"
    source.write_bytes(b"x" * EXT_HEADER + b"x" * PAGE_SIZE * 2)
    output = tmp_path / "plain.db"
    output.write_bytes(b"old database")

    calls = []

    def fake_decrypt(page_data: bytes, enc_key: bytes, skip_salt: int = 0) -> bytes:
        calls.append(skip_salt)
        if len(calls) == 1:
            page = bytearray(plain[:PAGE_SIZE])
            page[20] = 80
        elif len(calls) == 2:
            page = plain[PAGE_SIZE:]
        else:
            raise AssertionError("unexpected extra page")
        if skip_salt:
            return page[skip_salt : PAGE_SIZE - 48]
        return page[: PAGE_SIZE - 48]

    monkeypatch.setattr(refresh_module, "_decrypt_page", fake_decrypt)

    class FakeConnection:
        def execute(self, query: str):
            assert "sqlite_master" in query

            class FakeCursor:
                def fetchall(self):
                    return [("x",)]

            return FakeCursor()

        def close(self):
            pass

    monkeypatch.setattr(refresh_module.sqlite3, "connect", lambda _: FakeConnection())
    result = _decrypt_db(source, output, b"0" * 32)

    assert result is True
    data = output.read_bytes()
    assert data.startswith(b"SQLite format 3\x00")
    assert data[20] == 80
    assert len(data) == PAGE_SIZE * 2


def test_decryption_requires_expected_tables(tmp_path: Path, monkeypatch):
    source = tmp_path / "encrypted.db"
    source.write_bytes(b"x" * (EXT_HEADER + PAGE_SIZE))
    output = tmp_path / "plain.db"
    output.write_bytes(b"old database")

    monkeypatch.setattr(
        refresh_module,
        "_decrypt_page",
        lambda page_data, enc_key, skip_salt=0: b"x" * (PAGE_SIZE - 48 - skip_salt),
    )

    class FakeConnection:
        def execute(self, query: str):
            class FakeCursor:
                def fetchall(self):
                    return [("unrelated_table",)]

            return FakeCursor()

        def close(self):
            pass

    monkeypatch.setattr(refresh_module.sqlite3, "connect", lambda _: FakeConnection())

    result = _decrypt_db(
        source,
        output,
        b"0" * 32,
        required_tables={"group_msg_table"},
    )

    assert result is False
    assert output.read_bytes() == b"old database"


def test_integrity_failure_preserves_existing_output(tmp_path: Path, monkeypatch):
    source = tmp_path / "encrypted.db"
    source.write_bytes(b"x" * (EXT_HEADER + PAGE_SIZE))
    output = tmp_path / "plain.db"
    output.write_bytes(b"old database")

    monkeypatch.setattr(
        refresh_module,
        "_decrypt_page",
        lambda page_data, enc_key, skip_salt=0: b"x" * (PAGE_SIZE - 48 - skip_salt),
    )

    class FakeConnection:
        def execute(self, query: str):
            class FakeCursor:
                def fetchall(self):
                    if "sqlite_master" in query:
                        return [("group_msg_fts",)]
                    return [("database disk image is malformed",)]

            return FakeCursor()

        def close(self):
            pass

    monkeypatch.setattr(refresh_module.sqlite3, "connect", lambda _: FakeConnection())

    result = _decrypt_db(
        source,
        output,
        b"0" * 32,
        required_tables={"group_msg_fts"},
        check_integrity=True,
    )

    assert result is False
    assert output.read_bytes() == b"old database"


def test_core_outputs_publish_as_one_validated_set(tmp_path: Path):
    output = tmp_path / "output"
    staged = tmp_path / "staged"
    output.mkdir()
    staged.mkdir()
    for name in ("nt_msg.db", "group_info.db", "group_msg_fts.db"):
        (output / name).write_text(f"old-{name}")
        (staged / name).write_text(f"new-{name}")

    missing = refresh_module._publish_staged_outputs(
        staged,
        output,
        refreshed_names={"nt_msg.db", "group_info.db"},
        required_files={"nt_msg.db", "group_info.db", "group_msg_fts.db"},
    )

    assert missing == ["group_msg_fts.db"]
    assert (output / "nt_msg.db").read_text() == "old-nt_msg.db"
    assert (output / "group_info.db").read_text() == "old-group_info.db"

    missing = refresh_module._publish_staged_outputs(
        staged,
        output,
        refreshed_names={"nt_msg.db", "group_info.db", "group_msg_fts.db"},
        required_files={"nt_msg.db", "group_info.db", "group_msg_fts.db"},
    )

    assert missing == []
    assert (output / "nt_msg.db").read_text() == "new-nt_msg.db"
    assert (output / "group_msg_fts.db").read_text() == "new-group_msg_fts.db"


def test_required_refresh_files_follow_active_collector_path():
    assert refresh_module._required_refresh_files(
        {"nt_msg.db", "group_info.db", "group_msg_fts.db"}
    ) == {"group_info.db", "group_msg_fts.db"}
    assert refresh_module._required_refresh_files(
        {"nt_msg.db", "group_info.db"}
    ) == {"group_info.db", "nt_msg.db"}


@pytest.mark.parametrize("fts_location", ["output", "encrypted"])
def test_refresh_rejects_unrefreshable_preferred_fts_source(tmp_path, monkeypatch, fts_location):
    output = tmp_path / "output"
    output.mkdir()
    for name in ("nt_msg.db", "group_info.db"):
        (output / name).write_text("previous")
    if fts_location == "output":
        (output / "group_msg_fts.db").write_text("stale preferred source")
    encrypted = tmp_path / "encrypted"
    encrypted.mkdir()
    names = ["nt_msg.db", "group_info.db"] + (["group_msg_fts.db"] if fts_location == "encrypted" else [])
    databases = []
    for index, name in enumerate(names):
        path = encrypted / name
        path.write_bytes(b"source")
        databases.append(("global", str(path), bytes([index + 1]) * 16))
    original_isdir = refresh_module.os.path.isdir
    monkeypatch.setattr(refresh_module.os.path, "isdir",
                        lambda path: True if "Tencent Files" in str(path) else original_isdir(path))
    monkeypatch.setattr(refresh_module, "_collect_db_info", lambda _: (databases, {}))
    monkeypatch.setattr(refresh_module, "_derive_enc_key", lambda *_: b"k" * 32)
    monkeypatch.setattr(refresh_module, "_verify_key_hmac", lambda page, _: page[0] != 3)
    def decrypt(source, destination, key, **kwargs):
        destination.write_text("new")
        return True
    monkeypatch.setattr(refresh_module, "_decrypt_db", decrypt)
    result = refresh_module.refresh_database(qq_number=123, output_dir=output,
                                            snapshot_root=tmp_path / "snapshots", pid=42)
    assert result.success is False
    assert any("group_msg_fts.db" in error for error in result.errors)
    assert (output / "nt_msg.db").read_text() == "previous"
    assert (output / "group_info.db").read_text() == "previous"


@pytest.mark.parametrize("managed", [True, False])
def test_refresh_snapshot_cache_has_optional_owner_and_lifetime_lease(tmp_path, monkeypatch, managed):
    from qq_digest.storage_files import StorageBusy, cache_lock, cache_metadata
    output = tmp_path / "output"
    snapshots = tmp_path / "snapshots"
    owner = tmp_path / "data"
    encrypted = tmp_path / "source.db"
    encrypted.write_bytes(b"source")
    original_isdir = refresh_module.os.path.isdir
    monkeypatch.setattr(refresh_module.os.path, "isdir",
                        lambda path: True if "Tencent Files" in str(path) else original_isdir(path))
    monkeypatch.setattr(refresh_module, "_collect_db_info", lambda _: ([("global", str(encrypted), b"s" * 16)], {}))
    monkeypatch.setattr(refresh_module, "_derive_enc_key", lambda *_: b"k" * 32)
    monkeypatch.setattr(refresh_module, "_verify_key_hmac", lambda *_: True)
    seen = []
    def decrypt(source, destination, key, **kwargs):
        run = source.parent.parent
        if managed:
            assert cache_metadata(run, owner)["prefix"] == "refresh-"
            with pytest.raises(StorageBusy):
                with cache_lock(run):
                    pass
        else:
            assert not (run / ".qqdigest-cache.json").exists()
        seen.append(run)
        destination.write_bytes(b"decrypted")
        return True
    monkeypatch.setattr(refresh_module, "_decrypt_db", decrypt)
    kwargs = {"cache_owner": owner} if managed else {}
    refresh_module.refresh_database(qq_number=123, output_dir=output, snapshot_root=snapshots, pid=42, **kwargs)
    assert seen and not seen[0].exists()


def synthetic_refresh_source(tmp_path, monkeypatch):
    """Use local synthetic snapshots; never inspect a real account or process."""
    encrypted = tmp_path / 'synthetic-encrypted'
    encrypted.mkdir()
    databases = []
    for name in ('group_info.db', 'nt_msg.db'):
        path = encrypted / name
        path.write_bytes(b'synthetic-encrypted-bytes')
        databases.append(('synthetic', str(path), b's' * 16))
    original_isdir = refresh_module.os.path.isdir
    monkeypatch.setattr(refresh_module.os.path, 'isdir',
                        lambda path: True if 'Tencent Files' in str(path) else original_isdir(path))
    monkeypatch.setattr(refresh_module, '_collect_db_info', lambda _: (databases, {}))
    monkeypatch.setattr(refresh_module, '_derive_enc_key', lambda *_: b'k' * 32)
    monkeypatch.setattr(refresh_module, '_verify_key_hmac', lambda *_: True)
    def decrypt(source, destination, key, **kwargs):
        destination.write_bytes(b'synthetic-new-database')
        return True
    monkeypatch.setattr(refresh_module, '_decrypt_db', decrypt)
    return tmp_path / 'synthetic-output'


def test_source_success_signal_only_after_actual_core_refresh(tmp_path, monkeypatch):
    import json
    from datetime import datetime
    output = synthetic_refresh_source(tmp_path, monkeypatch)
    result = refresh_module.refresh_database(qq_number=123, output_dir=output, pid=42)
    assert result.success is True
    status = json.loads((output / 'source-refresh.json').read_text(encoding='utf-8'))
    assert set(status) == {'version','state','started_at','checked_at','refreshed_at','error_code'}
    assert status['version']==2 and status['state']=='ok'
    assert datetime.fromisoformat(status['refreshed_at']) >= datetime.fromisoformat(status['started_at'])
    assert not list(output.glob('.source-refresh-*.tmp'))
    saved = (output / 'source-refresh.json').read_bytes()
    monkeypatch.setattr(refresh_module, '_verify_key_hmac', lambda *_: False)
    assert refresh_module.refresh_database(qq_number=123, output_dir=output, pid=42).success is False
    failed=json.loads((output/'source-refresh.json').read_text(encoding='utf-8'))
    assert failed['state']=='failed' and failed['refreshed_at']==status['refreshed_at']
    assert failed['error_code']=='keys_unavailable'
    assert (output / 'nt_msg.db').read_bytes() == b'synthetic-new-database'


def test_cached_database_validation_does_not_advance_refresh_signal(tmp_path, monkeypatch):
    output = tmp_path / 'synthetic-cache'
    output.mkdir()
    tables = {'group_info.db': 'group_list("60001", "60007")',
              'nt_msg.db': 'group_msg_table("40001", "40020", "40021", "40050", "40800", "40027")'}
    for filename, definition in tables.items():
        with sqlite3.connect(output / filename) as connection:
            connection.execute('CREATE TABLE ' + definition)
    signal = output / 'source-refresh.json'
    signal.write_text('{"version":1,"started_at":"2026-11-26T10:00:00+00:00","refreshed_at":"2026-11-26T10:00:00+00:00"}', encoding='utf-8')
    before = signal.read_bytes()
    assert refresh_module.refresh_database(qq_number=0, output_dir=output).success is True
    assert signal.read_bytes() == before


def test_signal_write_failure_preserves_successful_database_refresh(tmp_path, monkeypatch):
    output = synthetic_refresh_source(tmp_path, monkeypatch)
    real_replace = refresh_module.os.replace
    def replace(source, target):
        if Path(target).name == 'source-refresh.json':
            raise PermissionError('synthetic write denial')
        return real_replace(source, target)
    monkeypatch.setattr(refresh_module.os, 'replace', replace)
    assert refresh_module.refresh_database(qq_number=123, output_dir=output, pid=42).success is True
    assert (output / 'nt_msg.db').read_bytes() == b'synthetic-new-database'
    assert not (output / 'source-refresh.json').exists()
    assert not list(output.glob('.source-refresh-*.tmp'))

def test_refresh_exception_records_source_failure_event(tmp_path,monkeypatch):
    import json
    output=tmp_path/'exception-output';output.mkdir()
    def denied():raise PermissionError('private-path-must-not-leak')
    monkeypatch.setattr(refresh_module,'_find_qq_main_pid',denied)
    with pytest.raises(PermissionError):refresh_module.refresh_database(qq_number=123,output_dir=output)
    event=json.loads((output/'source-refresh.json').read_text(encoding='utf-8'))
    assert event['version']==2 and event['state']=='failed'
    assert event['error_code']=='other'
    assert 'private-path' not in json.dumps(event)
