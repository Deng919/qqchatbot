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

from qq_wechat_reader.archive_mcp import start_plan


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
                     "expected_binding": "binding", "archive_path": str(path), "account_dir": str(account)}],
    }), encoding="utf-8")
    cmd = StdioServerParameters(command=sys.executable,
                                args=["-B", "-m", "qq_wechat_reader.archive_mcp", "--config", str(config)])

    async def run():
        async with stdio_client(cmd) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=15) as session:
                await session.initialize()
                assert {t.name for t in (await session.list_tools()).tools} == {
                    "list_groups", "search_messages", "get_message_context", "search_shares",
                    "update_messages", "download_attachment", "start_collection",
                }

                async def call(name, **args):
                    result = await session.call_tool(name, args)
                    assert not result.is_error, result.content
                    return result.structured_content

                scope = {"source_id": "wechat", "group_id": "group"}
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
                assert (await call("start_collection"))["status"] == "not_configured"

    asyncio.run(run())


def test_start_targets_only_independent_windows_task(monkeypatch):
    from qq_wechat_reader import archive_mcp

    calls = []
    fake = type("Platform", (), {"platform": "win32"})
    monkeypatch.setattr(archive_mcp, "sys", fake)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: (
        calls.append(args) or subprocess.CompletedProcess(args, 0)
    ))
    assert start_plan({"windows_task": "QQDigest-WeChatArchive"})["status"] == "not_configured"
    assert start_plan({"windows_task": "QQWeChatReader-ArchiveImport"})["status"] == "requested"
    assert calls == [["schtasks.exe", "/Run", "/TN", "QQWeChatReader-ArchiveImport"]]
