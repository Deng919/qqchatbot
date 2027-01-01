from datetime import datetime, timezone
import json
import sqlite3
import subprocess
import sys

from qq_wechat_reader import (AttachmentResolver, MessageStore, ReaderService,
                              UnifiedArchiveRuntime, WeChatNativeAttachmentProvider,
                              WeChatReader)
from qq_wechat_reader.adapters import QQReader, WeChatArchiveReader, WeChatSourceConfig


def make_qq(tmp_path):
    from contextlib import closing
    root = tmp_path / "qq"
    root.mkdir()
    with closing(sqlite3.connect(root / "group_info.db")) as db, db:
        db.execute('CREATE TABLE group_list ("60001" INTEGER,"60007" TEXT,"60040" BLOB)')
        db.execute('INSERT INTO group_list VALUES (100,?,?)', ("QQ synthetic", b""))
    with closing(sqlite3.connect(root / "nt_msg.db")) as db, db:
        db.execute('CREATE TABLE group_msg_table ("40001" INTEGER,"40020" TEXT,"40021" TEXT,"40027" INTEGER,"40050" INTEGER,"40800" BLOB)')
        db.execute('INSERT INTO group_msg_table VALUES (?,?,?,?,?,?)', (9001, "12345", "100", 12345, 1790000000, b""))
    with closing(sqlite3.connect(root / "group_msg_fts.db")) as db, db:
        db.execute('''CREATE TABLE group_msg_fts (
            "41700" INTEGER PRIMARY KEY,"40001" INTEGER,"40050" INTEGER,"40020" TEXT,
            "40021" TEXT,"40027" INTEGER,"41701" TEXT,"41702" TEXT,"41703" TEXT,"41704" TEXT)''')
        db.execute('INSERT INTO group_msg_fts VALUES (?,?,?,?,?,?,?,?,?,?)',
                   (1, 9001, 1790000000, "12345", "100", 100, "hello", "", "2", "0"))
    return root


def make_wechat(tmp_path):
    path = tmp_path / "wechat.sqlite"
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE binding(id INTEGER PRIMARY KEY,sha256 TEXT)')
        db.execute('INSERT INTO binding VALUES(1,?)', ('b' * 64,))
        db.execute('''CREATE TABLE archive_messages(platform TEXT,group_id TEXT,shard TEXT,local_id INTEGER,
            server_id TEXT,sender_id TEXT,create_time INTEGER,sort_seq INTEGER,message_type TEXT,content TEXT,raw_json TEXT,collected_at TEXT)''')
        db.execute('INSERT INTO archive_messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                   ('wechat','wx@chatroom','a.db',7,'server-7','wx-member',1790000000,1,'text','微信消息',json.dumps({'rawlocal_type':1}),'now'))
        db.execute('CREATE TABLE archive_sender_names(group_id TEXT,sender_id TEXT,display_name TEXT)')
        db.execute('INSERT INTO archive_sender_names VALUES(?,?,?)',('wx@chatroom','wx-member','微信备注'))
    return path


def test_qq_reader_is_standalone_and_preserves_group_and_sender(tmp_path):
    reader = QQReader(make_qq(tmp_path), 2942194160)
    groups = reader.discover_groups()
    assert groups[0].group_id == '100' and groups[0].name == 'QQ synthetic'
    rows = list(reader.read_messages('100', datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc)))
    assert len(rows) == 1
    assert rows[0].platform == 'qq'
    assert rows[0].sender.qq_number == 12345
    assert rows[0].sender.sender_id == '12345'
    assert rows[0].group_name == 'QQ synthetic'


def test_wechat_reader_keeps_platform_scoped_identity_and_names(tmp_path):
    source = WeChatSourceConfig('wechat:test', 'wx-account', 'internal-1', 'wx@chatroom', '微信 synthetic', make_wechat(tmp_path))
    reader = WeChatArchiveReader(source)
    rows = list(reader.read_messages('internal-1', datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc)))
    assert len(rows) == 1
    assert rows[0].platform == 'wechat'
    assert rows[0].sender.sender_id == 'wx-member'
    assert rows[0].sender.display_name == '微信备注'
    assert rows[0].sender.qq_number is None
    assert rows[0].raw['wechat']['group_id'] == 'wx@chatroom'


def test_service_store_syncs_idempotently_and_keeps_cursor(tmp_path):
    source = WeChatSourceConfig('wechat:test', 'wx-account', 'internal-1', 'wx@chatroom', '微信 synthetic', make_wechat(tmp_path))
    store = MessageStore(tmp_path / 'reader.sqlite')
    service = ReaderService([WeChatArchiveReader(source)], store)
    try:
        result = service.sync('wechat:test', 'internal-1', window_days=365, now=datetime(2027, 1, 1, tzinfo=timezone.utc))
        assert result['inserted'] == 1 and result['skipped'] == 0
        second = service.sync('wechat:test', 'internal-1', window_days=365, now=datetime(2027, 1, 1, tzinfo=timezone.utc))
        assert second['inserted'] == 0 and second['skipped'] == 1
        assert store.connection.execute('SELECT COUNT(*) FROM reader_messages').fetchone()[0] == 1
        assert store.cursor('wechat:test', 'internal-1')[0] is not None
        assert store.connection.execute("SELECT COUNT(*) FROM reader_sync_runs WHERE status='success'").fetchone()[0] == 2
    finally:
        store.close()


def test_package_import_does_not_load_qq_digest():
    result = subprocess.run(
        [sys.executable, '-c',
         'import sys, qq_wechat_reader; assert not any(name == "qq_digest" or name.startswith("qq_digest.") for name in sys.modules)'],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_added_qq_group_is_included_on_next_cycle_of_existing_service(tmp_path):
    from contextlib import closing
    from qq_wechat_reader.cli import open_service

    qq = make_qq(tmp_path)
    with closing(sqlite3.connect(qq / "group_info.db")) as db:
        db.execute('INSERT INTO group_list VALUES (101,?,?)', ("Other synthetic group", b""))
        db.commit()
    settings = {"store_path": str(tmp_path / "reader.sqlite"),
                "sources": [{"kind": "qq", "source_id": "qq-local", "account_id": "10001",
                             "db_dir": str(qq), "group_ids": ["101"]}]}
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    with open_service(settings) as scheduled:
        first = scheduled.sync_all(window_days=365, now=now)
        assert [entry["group_id"] for entry in first] == ["101"]
        with open_service(settings) as enrollment:
            assert enrollment.add_group("qq-local", "999")["status"] == "not_found"
            assert enrollment.add_group("qq-local", "100")["status"] == "added"
            assert enrollment.add_group("qq-local", "100")["status"] == "already_enabled"
        assert settings["sources"][0]["group_ids"] == ["101"]
        result = {entry["group_id"]: entry for entry in scheduled.sync_all(window_days=365, now=now)}
        assert set(result) == {"100", "101"} and result["100"]["inserted"] == 1
        again = {entry["group_id"]: entry for entry in scheduled.sync_all(window_days=365, now=now)}
        assert again["100"]["inserted"] == 0 and again["100"]["skipped"] == 1


def test_sync_all_identifies_a_configured_group_missing_from_current_catalog(tmp_path):
    qq = make_qq(tmp_path)
    settings = {"store_path": str(tmp_path / "reader.sqlite"),
                "sources": [{"kind": "qq", "source_id": "qq-local", "account_id": "10001",
                             "db_dir": str(qq), "group_ids": ["100", "999"]}]}
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    from qq_wechat_reader.cli import open_service

    with open_service(settings) as service:
        results = service.sync_all(window_days=365, now=now)
    missing = next(item for item in results if item.get("group_id") == "999")
    assert missing == {"source_id": "qq-local", "group_id": "999",
                       "group_name": "", "status": "unavailable",
                       "error_code": "group_not_in_catalog"}


def test_cli_read_outputs_each_message_as_jsonl(tmp_path):
    archive = make_wechat(tmp_path)
    config = tmp_path / "reader.json"
    config.write_text(json.dumps({
        "sources": [{
            "kind": "wechat", "source_id": "wechat:test", "account_id": "wx-account",
            "group_id": "internal-1", "native_group_id": "wx@chatroom",
            "group_name": "微信 synthetic", "archive_path": str(archive),
        }],
    }), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "qq_wechat_reader.cli", "--config", str(config), "read",
         "--source-id", "wechat:test", "--group-id", "internal-1",
         "--start", "2026-01-01T00:00:00Z", "--end", "2027-01-01T00:00:00Z"],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(rows) == 1
    assert rows[0]["message_id"].startswith("wx-")
    assert rows[0]["raw"]["wechat"]["server_id"] == "server-7"
    assert rows[0]["sender"]["display_name"] == "微信备注"


def test_wechat_image_keeps_metadata_without_loading_bytes(tmp_path):
    path = tmp_path / "wechat-media.sqlite"
    content = '''wx-member:<msg><img md5="0123456789abcdef0123456789abcdef"
        length="1234" cdnthumbwidth="640" cdnthumbheight="480" /></msg>'''
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE binding(id INTEGER PRIMARY KEY,sha256 TEXT)')
        db.execute('INSERT INTO binding VALUES(1,?)', ('b' * 64,))
        db.execute('''CREATE TABLE archive_messages(platform TEXT,group_id TEXT,shard TEXT,local_id INTEGER,
            server_id TEXT,sender_id TEXT,create_time INTEGER,sort_seq INTEGER,message_type TEXT,content TEXT,raw_json TEXT,collected_at TEXT)''')
        db.execute('INSERT INTO archive_messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                   ('wechat','wx@chatroom','a.db',8,'server-8','wx-member',1790000000,1,'image',
                    content,json.dumps({'rawlocal_type':3}),'now'))
    source = WeChatSourceConfig('wechat:test', 'wx-account', 'internal-1', 'wx@chatroom', '微信 synthetic', path)
    rows = list(WeChatArchiveReader(source).read_messages(
        'internal-1', datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc)))
    assert len(rows) == 1
    assert rows[0].attachments[0]['kind'] == 'image'
    assert rows[0].attachments[0]['md5'] == '0123456789abcdef0123456789abcdef'
    assert rows[0].attachments[0]['availability'] == 'remote_only'
    assert rows[0].attachments[0]['path'] == ''


def test_attachment_resolver_materializes_only_when_requested(tmp_path):
    source = tmp_path / 'source.png'
    source.write_bytes(b'local image bytes')
    cache = tmp_path / 'cache'
    resolver = AttachmentResolver(cache_dir=cache, allowed_roots=[tmp_path])
    reference = {'kind': 'image', 'name': 'picture.png', 'path': str(source),
                 'md5': __import__('hashlib').md5(source.read_bytes()).hexdigest()}
    inspected = resolver.inspect(reference)
    assert inspected.status == 'available'
    assert not cache.exists()
    materialized = resolver.materialize(reference)
    assert materialized.read_bytes() == b'local image bytes'
    assert resolver.materialize(reference) == materialized


def test_wechat_reader_unifies_archive_and_lazy_attachment_entrypoint(tmp_path):
    archive = make_wechat(tmp_path)
    source = WeChatSourceConfig('wechat:test', 'wx-account', 'internal-1', 'wx@chatroom', '微信 synthetic', archive)
    reader = WeChatReader(source, AttachmentResolver(cache_dir=tmp_path / 'cache'))
    rows = list(reader.read_messages(
        'internal-1', datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc)))
    assert reader.health().state == 'ok'
    assert len(rows) == 1
    assert reader.attachment_status(rows[0]) == []


def test_native_attachment_provider_loads_file_only_on_request(tmp_path):
    account = tmp_path / "wechat-account"
    file_dir = account / "msg" / "file" / "2026-12"
    file_dir.mkdir(parents=True)
    (file_dir / "notes.txt").write_bytes(b"wechat file")
    provider = WeChatNativeAttachmentProvider(account, tmp_path / "cache")
    reference = {"kind": "file", "name": "notes.txt", "size": 11,
                 "md5": __import__('hashlib').md5(b"wechat file").hexdigest()}
    assert provider.inspect(reference).status == "available"
    assert not (tmp_path / "cache").exists()
    assert provider.materialize(reference).read_bytes() == b"wechat file"


def test_native_attachment_provider_decrypts_wechat_v2_dat(tmp_path):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    import hashlib
    account = tmp_path / "wechat-account"
    chat_hash = hashlib.md5("wx@chatroom".encode()).hexdigest()
    image_dir = account / "msg" / "attach" / chat_hash / "2026-12" / "Img"
    image_dir.mkdir(parents=True)
    plain = b"\xff\xd8\xffsynthetic-image\xff\xd9"
    key = b"0123456789abcdef"
    aes_size = len(plain)
    pad = 16 - aes_size % 16
    encrypted = Cipher(algorithms.AES(key), modes.ECB()).encryptor().update(plain + bytes([pad]) * pad)
    xor_tail = bytes(value ^ 0x5A for value in b"tail")
    dat = b"\x07\x08\x56\x32\x08\x07" + aes_size.to_bytes(4, "little") + len(xor_tail).to_bytes(4, "little") + b"\x00" + encrypted + xor_tail
    md5 = hashlib.md5(plain).hexdigest()
    (image_dir / f"{md5}.dat").write_bytes(dat)
    provider = WeChatNativeAttachmentProvider(account, tmp_path / "cache",
                                               group_ids=["wx@chatroom"], image_key=key, xor_key=0x5A)
    reference = {"kind": "image", "name": "图片", "md5": md5,
                 "chat_id": "wx@chatroom", "remote_available": True}
    assert provider.inspect(reference).status == "available"
    output = provider.materialize(reference)
    assert output.read_bytes() == plain
    assert output.suffix == ".jpg"


def test_unified_runtime_collects_and_runs_reader_in_one_process(tmp_path):
    source = WeChatSourceConfig('wechat:test', 'wx-account', 'internal-1', 'wx@chatroom',
                                '微信 synthetic', make_wechat(tmp_path))
    store = MessageStore(tmp_path / 'runtime.sqlite')
    service = ReaderService([WeChatArchiveReader(source)], store)
    runtime = UnifiedArchiveRuntime(service, interval_seconds=1, window_days=365)
    try:
        first = runtime.collect_once(now=datetime(2027, 1, 1, tzinfo=timezone.utc))
        assert first[0]['inserted'] == 1
        assert runtime.run(max_cycles=1) == 1
        assert store.connection.execute('SELECT COUNT(*) FROM reader_messages').fetchone()[0] == 1
    finally:
        store.close()


def test_archive_worker_is_the_single_locked_entrypoint(tmp_path):
    from qq_wechat_reader.worker import run

    source_path = make_wechat(tmp_path)
    settings = {
        "store_path": str(tmp_path / "worker.sqlite"),
        "window_days": 365,
        "interval_seconds": 1,
        "sources": [{
            "kind": "wechat", "source_id": "wechat:test", "account_id": "wx-account",
            "group_id": "internal-1", "native_group_id": "wx@chatroom",
            "group_name": "微信 synthetic", "archive_path": str(source_path),
        }],
    }
    cycles = []
    assert run(settings, once=True, on_cycle=cycles.append) == 1
    assert cycles[0][0]["inserted"] == 1
    status = json.loads((tmp_path / "collection-status.json").read_text(encoding="utf-8"))
    assert status["sources"]["wechat:test"]["success"] == 1


def test_archive_worker_records_a_busy_source_instead_of_waiting_forever(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from qq_wechat_reader import worker

    source_path = make_wechat(tmp_path)
    settings = {
        "store_path": str(tmp_path / "worker.sqlite"),
        "window_days": 365,
        "interval_seconds": 1,
        "pipeline_lock_timeout_seconds": 1,
        "sources": [{
            "kind": "wechat", "source_id": "wechat:test", "account_id": "wx-account",
            "group_id": "internal-1", "native_group_id": "wx@chatroom",
            "group_name": "微信 synthetic", "archive_path": str(source_path),
        }],
    }

    @contextmanager
    def busy_lock(*args, **kwargs):
        raise TimeoutError("synthetic busy")
        yield

    monkeypatch.setattr(worker, "pipeline_lock", busy_lock)
    assert worker.run(settings, once=True) == 1
    status = json.loads((tmp_path / "collection-status.json").read_text(encoding="utf-8"))
    assert status["sources"]["wechat:test"]["errors"] == ["pipeline_busy"]


def test_archive_worker_keeps_failed_group_identity_in_status(tmp_path):
    from qq_wechat_reader.worker import run

    source_path = make_qq(tmp_path)
    settings = {
        "store_path": str(tmp_path / "worker.sqlite"),
        "window_days": 365,
        "interval_seconds": 1,
        "sources": [{"kind": "qq", "source_id": "qq-local", "account_id": "10001",
                     "db_dir": str(source_path), "group_ids": ["100", "999"]}],
    }
    assert run(settings, once=True) == 1
    status = json.loads((tmp_path / "collection-status.json").read_text(encoding="utf-8"))
    assert status["sources"]["qq-local"]["failed_groups"] == [{
        "group_id": "999", "name": "", "error_code": "group_not_in_catalog",
    }]


def test_disabled_config_group_and_fresh_directory_each_round(tmp_path):
    from qq_wechat_reader.cli import open_service
    from qq_wechat_reader.worker import run
    from qq_wechat_reader.pipeline_lock import pipeline_lock

    root = make_qq(tmp_path)
    source = {"kind": "qq", "source_id": "sample", "account_id": "42", "db_dir": str(root)}
    settings = {"sources": [source], "store_path": str(tmp_path / "store.sqlite"),
                "window_days": 365, "pipeline_lock_timeout_seconds": 1}
    with pipeline_lock(settings, timeout=1):
        cycles = []
        run(settings, once=True, on_cycle=cycles.append)
        assert cycles[0][0]["status"] == "success"
    for scope in ({}, {"group_ids": ["100"]}):
        source.update(scope)
        with open_service(settings) as service:
            assert service.remove_group("sample", "100")["status"] == "removed"
            assert service.sync_all() == []
            assert service.add_group("sample", "100")["status"] == "added"
            assert service.sync_all()[0]["status"] == "success"
    with open_service(settings) as service:
        assert service.sync_all()[0]["status"] == "success"
        with sqlite3.connect(root / "group_info.db") as db:
            db.execute("DELETE FROM group_list")
        assert service.sync_all()[0]["error_code"] == "group_not_in_catalog"


def test_published_db_can_be_replaced_during_read(tmp_path):
    from contextlib import closing
    from qq_wechat_reader.qq_snapshot import snapshot

    root = make_qq(tmp_path)
    reader = QQReader(root, 42)
    settings = {"store_path": str(tmp_path / "archive.sqlite")}
    fresh = root / "new.db"
    with closing(sqlite3.connect(fresh)) as db:
        db.executescript("CREATE TABLE group_list ([60001] INTEGER, [60007] TEXT);"
                         "INSERT INTO group_list VALUES (101, 'new');")
    with snapshot(settings, reader) as pinned:
        with closing(sqlite3.connect((pinned.db_dir / "group_info.db").as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            assert db.execute("SELECT [60001] FROM group_list").fetchone()[0] == 100
            fresh.replace(root / "group_info.db")
            assert db.execute("SELECT [60001] FROM group_list").fetchone()[0] == 100
    assert reader.group_catalog()[0].group_id == "101"
    assert not list(tmp_path.glob(".qq-read-*"))
