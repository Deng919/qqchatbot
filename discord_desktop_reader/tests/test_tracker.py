import asyncio
from contextlib import closing
from io import BytesIO
import json
import re
import shutil
import sqlite3
import subprocess
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from PIL import Image

from discord_desktop_reader.attachments import AttachmentUnavailable
from discord_desktop_reader.discord_desktop import DiscordDesktopAttachmentProvider
from discord_desktop_reader.mcp import create_server
from discord_desktop_reader.tracker import DEVTOOLS_SETTING, enable_desktop_console
from discord_desktop_reader.tracker_downloads import download_attachment


SERVER = "123456789012345"
PARENT = "123456789012346"
THREAD = "123456789012347"
AUTHOR = "123456789012348"
REPLY = "123456789012349"


def test_reloading_tracker_replaces_renderer_session(monkeypatch):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the renderer lifecycle test")

    from discord_desktop_reader import tracker

    assets = tracker.files(tracker.__package__).joinpath("tracker_assets")
    renderer_stubs = {
        "webpack.js": "",
        "discord.js": """
            const DISCORD = {
                isCompatible: () => true,
                initialize() {},
                setupMessageCallback() {
                    window.DISCORD_DESKTOP_READER_ON_UNLOAD.push(() => observers--);
                    observers++;
                    return () => false;
                },
                stopLoadingOlderMessages() {}
            };
        """,
        "dom.js": "",
        "settings.js": "",
        "gui.js": """
            const GUI = {
                showController() { controllers++; },
                hideController() { controllers--; },
                setStatus() {},
                createTrackingStyles() {},
                deleteTrackingStyles() {},
                hideSettings() {}
            };
        """,
    }

    def asset(name):
        if name in renderer_stubs:
            return SimpleNamespace(read_text=lambda **_: renderer_stubs[name])
        return assets.joinpath(name)

    monkeypatch.setattr(tracker, "files", lambda _: SimpleNamespace(
        joinpath=lambda _: SimpleNamespace(joinpath=asset)
    ))
    first = tracker.build_script(12345, "first-session", THREAD)
    second = tracker.build_script(12346, "second-session", REPLY)
    script = """
        const assert = require("node:assert/strict");
        let controllers = 0;
        let observers = 0;
        let nextTimer = 0;
        const timers = new Set();
        global.window = {
            location: { origin: "https://discord.com" },
            setInterval() { timers.add(++nextTimer); return nextTimer; },
            clearInterval(id) { timers.delete(id); },
            clearTimeout() {}
        };
        global.alert = () => { throw new Error("Unexpected renderer alert"); };
    """ + f"""
        assert.equal(eval({json.dumps(first)}), true);
        assert.deepEqual([controllers, observers, timers.size], [1, 1, 1]);
        assert.equal(eval({json.dumps(second)}), true);
        assert.deepEqual([controllers, observers, timers.size], [1, 1, 1]);
        window.DISCORD_DESKTOP_READER_UNLOAD();
        assert.deepEqual([controllers, observers, timers.size], [0, 0, 0]);
        assert.equal(window.DISCORD_DESKTOP_READER_LOADED, undefined);
    """
    subprocess.run([node, "-"], input=script, text=True, encoding="utf-8",
                   check=True, capture_output=True, timeout=10)


def test_embedded_tracker_archives_post_and_reply_via_loopback(tmp_path, monkeypatch):
    scripts = []
    downloads = []
    monkeypatch.setattr("discord_desktop_reader.tracker.copy_tracking_script", scripts.append)
    payload = b"test bytes"

    def fetch(request, *, timeout):
        downloads.append(request.full_url)
        response = BytesIO(payload)
        response.status = 200
        response.headers = {"Content-Length": str(len(payload))}
        return response

    monkeypatch.setattr("discord_desktop_reader.tracker_downloads.build_opener", lambda *_: SimpleNamespace(open=fetch))
    tracker_server = create_server({"store_path": str(tmp_path / "reader.sqlite"),
                                    "download_dir": str(tmp_path / "exports"),
                                    "sources": [{"kind": "discord", "desktop_path": str(tmp_path),
                                                 "attachment_cache_dir": str(tmp_path / "files")}]})

    def as_renderer(port, token):
        def post(path, data, *, origin="https://discord.com", credential=token):
            request = Request(f"http://127.0.0.1:{port}/{path}", data=json.dumps(data).encode(),
                              headers={"Origin": origin, "X-DHT-Token": credential, "Content-Type": "application/json"})
            try:
                with urlopen(request, timeout=5) as response:
                    return response.status, response.read().decode()
            except HTTPError as exc:
                return exc.code, ""

        scope = {"server": {"id": SERVER, "name": "测试", "type": "SERVER"},
                 "channel": {"id": THREAD, "name": "论坛帖", "extra": {"parent": PARENT}}}
        assert post("track-channel", scope, credential="invalid")[0] == 403
        assert post("track-channel", scope, origin="https://example.com")[0] == 403
        assert post("track-channel", scope) == (200, "")
        assert post("track-users", [{"id": AUTHOR, "name": "writer", "displayName": "访客"}]) == (200, "")
        newer = {"id": REPLY, "sender": AUTHOR, "channel": THREAD, "text": "回复",
                 "timestamp": 1760000000000, "repliedToId": THREAD}
        older = {"id": THREAD, "sender": AUTHOR, "channel": THREAD, "text": "翻页找到的正文",
                 "timestamp": 1750000000000,
                 "attachments": [{"id": "123456789012350", "name": "image.png", "size": 10,
                                  "url": "https://cdn.discordapp.com/attachments/123456789012347/123456789012350/image.png"}]}
        assert post("track-messages", [newer]) == (200, "1")
        assert post("track-messages", [newer, older]) == (200, "1")
        assert post("track-messages", [newer, older]) == (200, "0")
        assert post("track-channel", {**scope, "channel": {"id": PARENT, "name": "另一个频道"}})[0] == 400
        assert post("track-messages", [{**newer, "channel": PARENT}])[0] == 400

    async def exercise():
        started = await tracker_server.call_tool("start_history_tracking", {"group_id": THREAD, "manual": True})
        try:
            settings = started.structured_content
            assert settings["status"] == "waiting_for_client"
            assert settings["copied_to_clipboard"]
            script, = scripts
            assert "loadOlderMessages" in script
            token = re.search(r'const token = "([\w-]+)"', script).group(1)
            as_renderer(settings["port"], token)
            status = await tracker_server.call_tool("history_tracking_status", {})
            assert status.structured_content["inserted"] == 2
            context = await tracker_server.call_tool("get_message_context", {
                "source_id": "discord-desktop", "group_id": THREAD, "msg_id": THREAD,
            })
            messages = context.structured_content["messages"]
            assert [(m["text"], m["message_type"], m["sender_name"]) for m in messages] == [
                ("翻页找到的正文", "thread_starter", "访客"), ("回复", "reply", "访客"),
            ]
            assert messages[0]["attachments"][0]["name"] == "image.png"
        finally:
            await tracker_server.call_tool("stop_history_tracking", {})
        export = await tracker_server.call_tool("download_attachment", {
            "source_id": "discord-desktop", "group_id": THREAD, "msg_id": THREAD,
            "attachment_id": messages[0]["attachments"][0]["attachment_id"],
        })
        assert export.structured_content["status"] == "saved"
        assert export.structured_content["variant"] == "original"

    asyncio.run(exercise())
    assert downloads == ["https://cdn.discordapp.com/attachments/123456789012347/123456789012350/image.png"]
    assert (tmp_path / "exports" / "image.png").read_bytes() == payload
    with closing(sqlite3.connect(tmp_path / "reader.sqlite")) as db:
        assert db.execute("SELECT COUNT(*) FROM reader_messages").fetchone()[0] == 2


def test_enable_console_preserves_discord_settings(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"other":"设置"}', encoding="utf-8")
    assert enable_desktop_console(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"other": "设置", DEVTOOLS_SETTING: True}
    assert not enable_desktop_console(tmp_path)


def test_attachment_download_discards_mismatched_bytes(tmp_path, monkeypatch):
    provider = DiscordDesktopAttachmentProvider({}, tmp_path)
    response = BytesIO(b"short")
    response.status = 200
    response.headers = {}
    monkeypatch.setattr("discord_desktop_reader.tracker_downloads.build_opener",
                        lambda *_: SimpleNamespace(open=lambda *_args, **_kwargs: response))
    reference = {"id": "42", "name": "test.png", "size": 10,
                 "url": "https://cdn.discordapp.com/attachments/10/42/test.png"}

    with pytest.raises(AttachmentUnavailable, match="未传输完整"):
        download_attachment(provider, reference, 100, "Fixture")

    assert not any(file.is_file() for file in tmp_path.rglob("*"))


def test_complete_different_image_is_exported_as_a_copy(tmp_path, monkeypatch):
    from discord_desktop_reader.cli import make_service
    from discord_desktop_reader.mcp import _save_attachment

    settings = {"download_dir": str(tmp_path / "downloads"),
                "sources": [{"kind": "discord", "attachment_cache_dir": str(tmp_path / "attachments")}]}
    source = next(iter(make_service(settings, writable=False).sources.values()))
    body = BytesIO()
    Image.new("RGB", (20, 30), "blue").save(body, "WEBP")
    payload = body.getvalue()
    body.seek(0)
    body.status = 200
    body.headers = {"Content-Length": str(len(payload))}
    monkeypatch.setattr("discord_desktop_reader.tracker_downloads.build_opener",
                        lambda *_: SimpleNamespace(open=lambda *_args, **_kwargs: body))
    reference = {"id": "42", "kind": "image", "name": "test.png", "size": len(payload) + 100,
                 "url": "https://cdn.discordapp.com/attachments/10/42/test.png"}

    assert download_attachment(source.attachments, reference, 1000, "Fixture") == "usable_copy"
    assert source.attachments.archived_path(reference) is None
    export = _save_attachment(settings, source, reference)
    assert export["variant"] == "usable_copy"
    assert (tmp_path / "downloads" / "test - 副本.webp").read_bytes() == payload

    source.attachments.materialize(reference, body=b"x" * reference["size"])
    assert _save_attachment(settings, source, reference)["variant"] == "original"
