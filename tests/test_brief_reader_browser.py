"""Independent Chromium against a synthetic archive. No collector, scheduler or external AI."""
import json
import socket
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import uvicorn
from qq_digest.models import NormalizedMessage

from tests.test_event_brief import seed_report
from tests.test_summary_reading import add_report, reading_client


def test_brief_reader_workflow(reading_client, tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    client, archive, config = reading_client
    seed_report(archive, tmp_path, config)
    prior = datetime(2026, 12, 1, 18, tzinfo=ZoneInfo(config.summary.timezone))
    archive.ingest([NormalizedMessage(group_id=11, msg_id="prior", timestamp=prior,
                    collected_at=prior, text="此前只开放了测试入口。", sender_qq=10001,
                    content_json={"sender_name": "小林"})])
    path = tmp_path / "11-2026-12-02.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["events"][0]["background_ids"] = ["prior"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    add_report(archive, tmp_path, group_id=22, report_date="2026-12-02",
               payload={"main_topics": [{"topic": "设计稿", "summary": "旧链接已停用。"}]})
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
                    page.goto(base + "/reports")
                    stories = page.locator(".brief-story")
                    expect = playwright.expect
                    expect(stories).to_have_count(2)
                    expect(page.locator("#summary-reading-count")).to_contain_text("共 4 条")
                    page.locator(".brief-all").click()
                    expect(stories).to_have_count(3)
                    page.locator(".brief-history summary").click()
                    expect(page.locator(".brief-history p")).to_have_text("此前只开放了测试入口。")
                    expect(page.locator(".brief-history .brief-quote-by")).to_have_text("12月01日 18:00 · 小林")
                    page.locator(".brief-history summary").click()
                    page.locator("#range-open-btn").click()
                    background = page.locator("#range-background")
                    expect(background).not_to_be_checked()
                    background.check()
                    posted = []
                    def fake_submit(route):
                        posted.append(route.request.post_data_json)
                        route.fulfill(status=422, json={"detail": "测试拦截，未生成"})
                    page.route("**/api/summaries", fake_submit)
                    page.locator("#range-submit-btn").click()
                    expect(page.locator("#range-result")).to_contain_text("测试拦截")
                    assert posted[0]["include_background"] is True and posted[0]["group_ids"] == [11]
                    expect(background).not_to_be_checked()
                    page.locator("#range-summary-panel .range-panel-header button").click()
                    for width in (1280, 901, 390, 340):
                        page.set_viewport_size({"width": width, "height": 820})
                        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                        expect(page.locator("#range-open-btn")).to_be_in_viewport()
                    page.locator(".brief-source").first.click()
                    expect(page.locator(".brief-quote")).to_have_count(3)
                    page.locator(".brief-context").last.click()
                    expect(page.locator(".message-context-row.is-anchor")).to_contain_text("周五中午")
                    page.get_by_text("返回引用原话", exact=True).click()
                    page.keyboard.press("Escape")
                    expect(page.locator("#summary-source-panel")).to_be_hidden()
                    page.locator("[data-focus=open]").click()
                    expect(stories).to_have_count(1)
                    expect(stories).to_contain_text("配音")
                    page.locator("[data-focus=all]").click()
                    expect(stories).to_have_count(3)
                    page.locator("#inbox-page-query").fill("压缩包")
                    expect(stories).to_have_count(1)
                    page.reload()
                    expect(stories).to_have_count(1)
                    expect(page.locator("#inbox-page-query")).to_have_value("压缩包")
                    page.locator("#summary-read-filter").select_option("unread")
                    expect(page.locator("#summary-reading-count")).to_have_text("1 条")
                    page.locator(".brief-title").click()
                    expect(page.locator("#inbox-detail-meta")).to_contain_text("· 已读")
                    expect(page.locator("#summary-reading-count")).to_have_text("0 条")
                    expect(page.locator("#inbox-point-detail")).to_be_visible()
                    page.locator("#inbox-back").click()
                    expect(page.locator(".brief-empty")).to_be_visible()
                    assert not errors
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            worker.join(5)
