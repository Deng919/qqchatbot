import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

pytest.importorskip("mcp.server.mcpserver")
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from qq_wechat_reader.archive_mcp import start_plan, start_upstream

if __package__:
    from .test_qq_wechat_reader import make_qq
else:
    from test_qq_wechat_reader import make_qq


def test_independent_mcp_imports_queries_and_downloads_without_desktop(tmp_path):
    path = tmp_path / "upstream.sqlite"
    account = tmp_path / "wechat"
    cached = account / "msg" / "file" / "报名表.pdf"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"synthetic file")
    digest = hashlib.md5(cached.read_bytes()).hexdigest()
    today = (datetime.now(timezone.utc) - timedelta(days=2)).date()
    now = int(datetime.combine(today, datetime.min.time(), timezone.utc).timestamp())
    card = (f"<msg><appmsg><type>6</type><title>报名表.pdf</title><appattach><totallen>14</totallen>"
            f"<filemd5>{digest}</filemd5></appattach></appmsg></msg>")
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""CREATE TABLE binding(id INTEGER PRIMARY KEY,sha256 TEXT);
            CREATE TABLE archive_messages(platform TEXT,group_id TEXT,shard TEXT,local_id INTEGER,
            server_id TEXT,sender_id TEXT,create_time INTEGER,sort_seq INTEGER,message_type TEXT,
            content TEXT,raw_json TEXT,collected_at TEXT);
            CREATE TABLE archive_sender_names(group_id TEXT,sender_id TEXT,display_name TEXT);
            INSERT INTO binding VALUES(1,'binding');
            INSERT INTO archive_sender_names VALUES('one@chatroom','sender','分享者');""")
        for i, (when, text, kind) in enumerate([(now, card, 49), (now+30, "这是最终版", 1),
                                                (now+86400, "下一天", 1)]):
            db.execute("INSERT INTO archive_messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("wechat", "one@chatroom", "source.db", i, str(i), "sender", when, i, "text",
                        text, json.dumps({"rawlocal_type": kind}), "unused"))
        db.commit()
    config = tmp_path / "reader.json"
    config.write_text(json.dumps({
        "timezone": "UTC", "store_path": str(tmp_path / "reader.sqlite"),
        "download_dir": str(tmp_path / "downloads"),
        "sources": [{"kind": "wechat", "source_id": "wechat", "account_id": "local",
                     "group_id": "group", "group_name": "测试群", "native_group_id": "one@chatroom",
                     "expected_binding": "binding", "archive_path": str(path), "account_dir": str(account),
                     "group_ids": []}],
    }), encoding="utf-8")
    cmd = StdioServerParameters(command=sys.executable,
                                args=["-B", "-m", "qq_wechat_reader.archive_mcp", "--config", str(config)])

    async def run():
        async with stdio_client(cmd) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=15) as session:
                await session.initialize()
                assert {t.name for t in (await session.list_tools()).tools} == {
                    "list_groups", "search_messages", "get_message_context", "search_shares",
                    "update_messages", "download_attachment", "start_collection", "start_archive_import",
                    "discover_source_groups", "add_group", "remove_group", "list_accounts", "get_status", "search_groups",
                }

                async def call(tool, **args):
                    result = await session.call_tool(tool, args)
                    assert not result.is_error, result.content
                    return result.structured_content

                scope = {"source_id": "wechat", "group_id": "group"}
                candidates = await call("discover_source_groups", platform="wechat", name="测试")
                assert candidates["total"] == 1
                assert candidates["groups"][0]["group_id"] == "group"
                assert not candidates["groups"][0]["collection_enabled"]
                assert (await call("add_group", source_id="wechat", group_id="other"))["status"] == "upstream_required"
                assert (await session.call_tool("update_messages", scope)).is_error
                assert (await call("add_group", **scope))["status"] == "added"
                assert (await call("add_group", **scope))["status"] == "already_enabled"
                candidates = await call("discover_source_groups", platform="wechat", name="测试")
                assert candidates["groups"][0]["collection_enabled"]
                batch = await call("update_messages", **scope, date_from=today.isoformat())
                assert batch["inserted"] == 2
                assert (await call("update_messages", **scope, date_from=today.isoformat()))["skipped"] == 2
                with closing(sqlite3.connect(path)) as db:
                    db.execute("DELETE FROM archive_messages")
                    db.commit()
                assert (await call("list_groups"))["groups"][0]["group_id"] == "group"
                found = await call("search_shares", **scope, sender="分享者", extension="pdf", query="报名表")
                hit = found["results"][0]
                assert found["total"] == 1 and hit["nearby"][0]["text"] == "这是最终版"
                context = await call("get_message_context", **scope, msg_id=hit["msg_id"])
                assert len(context["messages"]) == 2
                saved = await call("download_attachment", **scope, msg_id=hit["msg_id"],
                                   attachment_id=hit["attachments"][0]["attachment_id"])
                assert Path(saved["path"]).read_bytes() == cached.read_bytes()
                assert (await call("start_collection", platform="qq"))["status"] == "not_configured"
                assert (await call("start_collection", platform="wechat"))["status"] == "not_configured"
                assert (await call("start_archive_import"))["status"] == "not_configured"
                assert (await session.call_tool("start_collection", {})).is_error

    asyncio.run(run())


def test_each_start_targets_its_own_windows_task(tmp_path, monkeypatch):
    from qq_wechat_reader import archive_mcp

    calls = []
    fake = type("Platform", (), {"platform": "win32"})
    monkeypatch.setattr(archive_mcp, "sys", fake)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    states = iter(["Ready", "Running", "Ready", "UnexpectedAction"])

    def run(args, **kwargs):
        if args[0] == "powershell.exe":
            return subprocess.CompletedProcess(args, 0, next(states))
        calls.append(args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", run)
    (tmp_path / "collection-status.json").write_text(json.dumps({
        "updated_at": "2026-12-14T08:00:00+00:00",
        "sources": {"synthetic": {"inserted": 2, "success": 1, "failed": 0}},
    }), encoding="utf-8")
    config = {"windows_task": "QQWeChatReader-ArchiveImport",
              "wechat_windows_task": "QQDigest-WeChatArchive", "sources": [{"kind": "wechat"}],
              "store_path": str(tmp_path / "reader.sqlite")}
    assert start_upstream(config, "qq")["status"] == "not_configured"
    result = start_plan(config)
    assert result["status"] == "requested"
    assert result["last_completed_import"] == {
        "at": "2026-12-14T08:00:00+00:00", "inserted": 2, "groups_ok": 1, "groups_failed": 0,
    }
    assert start_upstream(config, "wechat")["status"] == "already_running"
    assert start_upstream(config, "wechat")["status"] == "requested"
    assert start_plan(config)["status"] == "unavailable"
    assert start_plan({"windows_task": "QQDigest-WeChatArchive"})["status"] == "not_configured"
    assert calls == [
        ["schtasks.exe", "/Run", "/TN", "QQWeChatReader-ArchiveImport"],
        ["schtasks.exe", "/Run", "/TN", "QQDigest-WeChatArchive"],
    ]


def test_last_import_exposes_failed_group_identity(tmp_path):
    from qq_wechat_reader.archive_mcp import _last_import

    (tmp_path / "collection-status.json").write_text(json.dumps({
        "updated_at": "2026-12-14T08:00:00+00:00",
        "sources": {"qq-local": {"inserted": 0, "success": 1, "failed": 1,
                                   "failed_groups": [{"group_id": "999", "name": "",
                                                      "error_code": "group_not_in_catalog"}]}},
    }), encoding="utf-8")
    result = _last_import({"store_path": str(tmp_path / "reader.sqlite")})
    assert result["failed_groups"] == [{"source_id": "qq-local", "group_id": "999",
                                        "name": "", "error_code": "group_not_in_catalog"}]


def test_qq_temporary_mcp_read_while_publishing(tmp_path, monkeypatch):
    from dataclasses import replace
    from qq_wechat_reader.adapters import QQReader
    from qq_wechat_reader.archive_mcp import create_server
    from qq_wechat_reader.pipeline_lock import pipeline_lock

    root = make_qq(tmp_path)
    with closing(sqlite3.connect(root / "profile_info.db")) as db:
        db.executescript("CREATE TABLE profile_info_v6 ([1002] INTEGER,[20002] TEXT);"
                         "INSERT INTO profile_info_v6 VALUES(42,'demo');")
    artifact = tmp_path / "example.pdf"
    artifact.write_bytes(b"synthetic attachment")
    read = QQReader.read_messages

    def with_file(self, group_id, start, end):
        for item in read(self, group_id, start, end):
            yield replace(item, attachments=({"kind": "file", "name": artifact.name,
                                             "md5": hashlib.md5(artifact.read_bytes()).hexdigest(),
                                             "path": str(artifact)},))

    monkeypatch.setattr(QQReader, "read_messages", with_file)
    archive = tmp_path / "reader.sqlite"
    settings = {"store_path": str(archive), "download_dir": str(tmp_path / "saved"),
                "sources": [{"kind": "qq", "source_id": "demo", "account_id": "42",
                             "db_dir": str(root), "group_ids": [], "attachment_roots": [str(tmp_path)]}]}
    server = create_server(settings)
    scope = {"source_id": "demo", "group_id": "100"}
    dates = {"date_from": "2026-09-20", "date_to": "2026-09-23"}

    async def call(name, **args):
        result = await server.call_tool(name, args)
        return result.structured_content

    async def run():
        with pipeline_lock(settings, timeout=1):
            assert (await call("list_accounts"))["accounts"][0]["nickname"] == "demo"
            group = (await call("search_groups", query="SYNTH"))["groups"][0]
            assert not group["in_archive"] and not group["collection_enabled"] and not group["stale"]
            assert group["account_id"] == "42"
            result = await call("search_messages", query="hello", **scope, **dates)
            assert result["mode"] == "source" and result["total"] == 1
            result = await call("search_shares", kind="file", extension="pdf", **scope, **dates)
            hit = result["results"][0]
            context = await call("get_message_context", msg_id=hit["msg_id"], **scope, **dates)
            assert context["messages"][0]["text"] == "hello"
            assert not (tmp_path / "saved").exists()
            saved = await call("download_attachment", msg_id=hit["msg_id"],
                               attachment_id=hit["attachments"][0]["attachment_id"], **scope, **dates)
            assert Path(saved["path"]).read_bytes() == artifact.read_bytes()
            assert not archive.exists() and not list(tmp_path.glob(".qq-read-*"))
            (root / "group_info.db").rename(root / "gone.db")
            stale = await call("search_groups", query="100")
            assert stale["groups"][0]["stale"] and stale["unavailable_sources"]
            (root / "gone.db").rename(root / "group_info.db")
            assert (await call("add_group", **scope))["status"] == "added"
            assert (await call("update_messages", **scope, **dates))["inserted"] == 1
            assert (await call("remove_group", **scope))["status"] == "removed"
            assert (await call("remove_group", **scope))["status"] == "already_disabled"
            after = (await call("search_groups", query="100"))["groups"][0]
            assert after["in_archive"] and not after["collection_enabled"]
            assert (await call("search_messages", query="hello", **scope))["mode"] == "archive"
            assert (await call("add_group", **scope))["status"] == "added"

    asyncio.run(run())


def test_on_demand_guardrails_and_busy_report(tmp_path):
    from qq_wechat_reader.archive_mcp import query_data, source_status
    from datetime import date

    settings = {"store_path": str(tmp_path / "reader.sqlite"),
                "sources": [{"kind": "qq", "source_id": "demo", "account_id": "42",
                             "db_dir": str(make_qq(tmp_path)), "group_ids": []}]}
    for src, gid, start in [("other", "100", 1), ("demo", "999", 1), ("demo", "100", 2)]:
        with pytest.raises(ValueError):
            with query_data(settings, timezone.utc, "source", src, gid, date(2026, 1, 1), date(2026, start, 1)):
                pytest.fail("invalid query")
    (tmp_path / "collection-status.json").write_text(json.dumps({
        "updated_at": "2026-12-01T01:00:00+00:00",
        "sources": {"demo": {"success": 0, "failed": 1, "inserted": 0, "errors": ["pipeline_busy"]}}}))
    (tmp_path / "qq-upstream-status.json").write_text(json.dumps({
        "state": "running", "sources": [{"source_id": "demo", "success": True, "message": "private"}]}))
    report = source_status(settings)
    assert report["import_busy_sources"] == ["demo"] and "private" not in json.dumps(report)
