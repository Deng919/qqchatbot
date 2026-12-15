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


def test_brief_reader_workflow(reading_client, tmp_path, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    client, archive, config = reading_client
    from qq_digest import group_avatars
    from PIL import Image
    monkeypatch.setattr(group_avatars.runtime_paths,'cache_root',lambda: tmp_path / 'cache')
    icon = group_avatars._path(config, 11)
    icon.parent.mkdir(parents=True)
    Image.new('RGB',(100,100),'#298597').save(icon)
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
                    expect(page.locator('.inbox-group-button .qq-group-avatar')).to_have_count(1)
                    expect(page.locator('.brief-story .qq-group-avatar')).to_have_count(1)
                    expect(page.locator('.inbox-group-button .group-mark').filter(has_text='产')).to_have_count(1)
                    expect(page.locator("#summary-reading-count")).to_contain_text("共 4 条")
                    expect(page.locator("#brief-legacy")).to_be_visible()
                    find_group = page.get_by_role("searchbox", name="筛选群聊")
                    find_group.fill("产品")
                    expect(page.locator(".inbox-group-button:visible")).to_have_count(2)
                    find_group.fill("不存在的群聊")
                    expect(page.locator("#group-not-found")).to_be_visible()
                    find_group.fill("")
                    page.locator("#brief-date").click()
                    expect(page.locator("#report-from")).to_be_focused()
                    page.locator("#summary-all-dates").click()
                    expect(page.locator(".scope-menu")).to_be_hidden()
                    expect(page.locator("#brief-date")).to_have_text("全部日期")
                    page.locator("#brief-date").click()
                    page.locator("#report-from").fill("2026-12-02")
                    page.locator("#report-to").fill("2026-12-02")
                    page.locator(".scope-title button").click()
                    expect(page.locator("#brief-date")).to_contain_text("12月2日")
                    page.locator(".brief-all").click()
                    expect(stories).to_have_count(3)
                    expect(page.locator("#brief-legacy")).to_be_hidden()
                    outline = page.locator("#brief-index button")
                    expect(outline).to_have_count(3)
                    expect(outline.last).to_be_visible()
                    outline.last.click()
                    expect(stories.last).to_be_in_viewport()
                    expect(stories.last.locator(".brief-title")).to_be_focused()
                    page.locator("#brief-density").click()
                    expect(page.locator(".brief-body").first).to_be_hidden()
                    expect(page.locator("#brief-index")).to_be_hidden()
                    page.reload()
                    expect(page.locator("#brief-density")).to_have_text("展开正文")
                    page.locator("#brief-density").click()
                    expect(page.locator(".brief-body").first).to_be_visible()
                    page.locator(".brief-history summary").click()
                    expect(page.locator(".brief-history p")).to_have_text("此前只开放了测试入口。")
                    expect(page.locator(".brief-history .brief-quote-by")).to_have_text("12月01日 18:00 · 小林")
                    page.locator(".brief-history summary").click()
                    page.locator("#range-open-btn").click()
                    page.locator('[data-period="week"]').click()
                    expect(page.locator(".range-date-grid")).to_be_hidden()
                    expect(page.locator("#range-time-mode")).to_have_value("week")
                    page.locator('[data-period="custom"]').click()
                    expect(page.locator("#range-start-date")).to_be_visible()
                    page.locator('[data-period="today"]').click()
                    expect(page.locator("#range-start-date")).to_have_value(page.locator("#range-end-date").input_value())
                    page.locator('[data-period="custom"]').click()
                    page.locator("#range-start-date").fill("2026-12-02")
                    page.locator("#range-end-date").fill("2026-12-02")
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
                    page.locator("#workspace-more summary").click()
                    expect(page.locator('#workspace-more a[href="/bookmarks"]')).to_be_in_viewport()
                    page.keyboard.press("Escape")
                    page.get_by_label("筛选群聊与日期", exact=True).click()
                    expect(page.locator("#report-from")).to_be_in_viewport()
                    page.keyboard.press("Escape")
                    bookmark = page.locator(".brief-save").first
                    bookmark.click()
                    expect(bookmark).to_have_text("已收藏")
                    page.locator(".brief-source").first.click()
                    expect(page.locator(".brief-quote")).to_have_count(3)
                    page.locator(".brief-context").last.click()
                    expect(page.locator(".message-context-row.is-anchor")).to_contain_text("周五中午")
                    page.locator(".message-context-row.is-anchor").get_by_text("整理成资料", exact=True).click()
                    expect(page.locator("#knowledge-save-submit")).to_be_enabled()
                    page.locator("#knowledge-save-title").fill("创意展最新安排")
                    page.locator("#knowledge-save-submit").click()
                    expect(page.locator("#knowledge-save-status")).to_contain_text("已保存到资料库")
                    page.keyboard.press("Escape")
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
                    page.locator("#workspace-more summary").click()
                    page.get_by_role("link", name="资料库", exact=True).click()
                    expect(page.locator("#bookmarks-list")).to_contain_text("创意展")
                    page.get_by_role("link", name="整理的资料", exact=True).click()
                    expect(page.locator("#knowledge-list")).to_contain_text("创意展最新安排")
                    page.locator("#knowledge-q").fill("没有这条资料")
                    page.locator("#knowledge-q").press("Enter")
                    page.get_by_text("清空筛选", exact=True).click()
                    expect(page.locator("#knowledge-list")).to_contain_text("创意展最新安排")
                    page.set_viewport_size({"width": 1280, "height": 900})
                    page.goto(base + "/groups")
                    expect(page.locator("#group-list .qq-group-avatar")).to_have_count(1)
                    toggle = page.locator("#group-list .toggle input").first
                    slider = page.locator("#group-list .slider").first
                    expect(toggle).to_be_checked()
                    toggle.focus()
                    for checked in (False, True):
                        with page.expect_response(lambda r: r.request.method == "PATCH" and "/api/groups/" in r.url) as saved:
                            page.keyboard.press("Space")
                        assert saved.value.ok
                        assert toggle.is_checked() == checked
                        assert slider.evaluate("n=>getComputedStyle(n,'::after').borderRightWidth") == ("2px" if checked else "0px")
                    page.goto(base + "/settings?section=appearance")
                    def mock_refresh(route):
                        assert route.request.post_data_json == {"send_group_ids_to_qq": True}
                        route.fulfill(json={"total":2,"updated":1})
                    page.route("**/api/groups/avatars/refresh", mock_refresh)
                    page.get_by_role("button",name="更新群头像").click()
                    expect(page.locator("#group-avatar-result")).to_contain_text("已更新 1 / 2")
                    assert not errors
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            worker.join(5)
