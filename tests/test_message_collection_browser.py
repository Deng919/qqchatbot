"""Independent Chromium against a synthetic archive. No collector, scheduler or external AI."""

import socket
import threading
import time

import pytest
import uvicorn

from tests.test_message_collection import seed
from tests.test_summary_reading import reading_client


def test_collection_workflow(reading_client):
    playwright = pytest.importorskip("playwright.sync_api")
    client, archive, _ = reading_client
    seed(archive)
    server = uvicorn.Server(uvicorn.Config(client.app, lifespan="off", log_level="error"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 8
            while not server.started and time.monotonic() < deadline:
                time.sleep(.02)
            assert server.started
            with playwright.sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    page = browser.new_page(reduced_motion="reduce")
                    page.set_default_timeout(6000)
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.request.post(base + "/login", form={"password": "password123"}, max_redirects=0)
                    page.goto(base + "/bookmarks")
                    page.get_by_role("link", name="群聊收集").click()
                    expect = playwright.expect
                    expect(page.locator(".mc-row")).to_have_count(7)
                    expect(page.locator(".mc-chat")).to_have_count(1)
                    expect(page.locator(".mc-chat .mc-row").first).to_be_hidden()
                    page.locator(".mc-chat summary").click()
                    expect(page.locator(".mc-chat .mc-row").first).to_be_visible()
                    page.locator("#mc-type").select_option("image")
                    expect(page.locator(".mc-row")).to_have_count(1)
                    expect(page.locator(".mc-name")).to_have_text("资料组 · 小林")
                    expect(page.locator(".mc-media")).to_contain_text("申请表.xlsx")
                    page.get_by_text("来源与上下文", exact=True).click()
                    expect(page.locator("#mc-info")).to_contain_text("QQ 消息索引")
                    expect(page.locator(".message-context-row.is-anchor")).to_contain_text("小林")
                    page.locator("#mc-close").click()
                    page.locator("#mc-search").fill("哈哈哈")
                    page.locator("#mc-search").press("Enter")
                    expect(page.locator(".mc-chat .mc-row")).to_be_visible()
                    page.locator("#mc-search").fill("")
                    page.locator("#mc-search").press("Enter")
                    expect(page.locator(".mc-row")).to_have_count(7)
                    page.locator("#mc-any").click()
                    expect(page.locator(".mc-row")).to_have_count(8)
                    page.locator("#mc-group").select_option("22")
                    expect(page.locator("#mc-list")).to_contain_text("其他群")
                    for width in (1366, 390, 340):
                        page.set_viewport_size({"width":width,"height":850})
                        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    assert not errors
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            worker.join(5)
