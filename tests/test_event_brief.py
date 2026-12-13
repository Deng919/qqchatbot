import json
from datetime import datetime
from zoneinfo import ZoneInfo

from qq_digest.ai.client import AIError, AIOutputLimit
from qq_digest.event_brief import edit_events
from qq_digest.models import NormalizedMessage
from qq_digest.report_sources import source_urls
from qq_digest.summary import SummaryResponse, _SourceLine
from tests.test_summary_reading import add_report, login, reading_client
from tests.test_summary_chunking import source, summarize

SOURCES = [
    "创意展 A 组周四 18 点前交压缩包。提交入口 https://example.org/a",
    "B 组也交压缩包吗？",
    "B 组只交海报，周四 16 点截止。https://example.org/b",
    "A 组网盘坏了，是不是要延期到下周？",
    "更正，A 组改到周五中午 12 点，已经提交成功的不用再交，入口不变。",
    "短片只有预览，配音没录完。下周发布只是预计，还没确定。",
]

DRAFT = {
    "group_id": 11, "overview": "", "conclusions": [], "resources": [], "tasks": [],
    "open_questions": [], "candidates": [],
    "announcements": [
        {"text": "创意展 A 组原定周四提交", "message_ids": ["m1"]},
        {"text": "B 组周四 16 点收海报", "message_ids": ["m2", "m3"]},
        {"text": "A 组延至周五中午", "message_ids": ["m5"]},
    ],
    "main_topics": [{"topic": "短片进度", "summary": "具体发布时间未定", "message_ids": ["m6"]}],
}

STORIES = [
    dict(facts=[1, 3], kind="通知", title="创意展 A 组延期，已提交的不用重交",
         body="网盘出故障后，有人猜测会延到下周。随后群里更正了原定周四 18 点的安排，入口不变。",
         action="还没交的 A 组成员请在周五中午 12 点前提交压缩包。", sources=[1, 4, 5],
         links=[dict(label="提交压缩包", url="https://example.org/a", source=1)]),
    dict(facts=[2], kind="通知", title="B 组仍在周四 16 点截止",
         body="有同学问是否也要打包。群里答复，B 组只交海报，使用单独的提交入口。",
         sources=[2, 3], links=[dict(label="提交海报", url="https://example.org/b", source=3)]),
    dict(facts=[4], kind="待确认", title="短片还在录配音，发布时间未定",
         body="目前只有预览版。作者预计下周发布，具体日期还没有定下来。", sources=[6]),
]


def edition(stories=STORIES):
    class Editor:
        def chat(self, messages):
            data = json.loads(messages[1]["content"])
            assert data["messages"][3][-1] == SOURCES[3]
            assert len(messages[1]["content"]) <= 6000
            if stories is None:
                raise AIError("unavailable")
            return {"events": stories}

    lines = [_SourceLine(f"m{i}", f"[m{i}|12:0{i}|小林] ", text) for i, text in enumerate(SOURCES, 1)]
    return edit_events(Editor(), SummaryResponse.model_validate(DRAFT), lines, 6000)


def seed_report(archive, root, config, stories=STORIES):
    stamp = datetime(2026, 12, 2, 12, tzinfo=ZoneInfo(config.summary.timezone))
    archive.ingest([NormalizedMessage(
        group_id=11, msg_id=f"m{i}", timestamp=stamp.replace(minute=i), collected_at=stamp,
        text=text, content_json={"sender_name": "小林" if i % 2 else "阿青"},
    ) for i, text in enumerate(SOURCES, 1)])
    payload = {**DRAFT, "evidence_version": 1, "brief_version": 2, "events": edition(stories)}
    report_id, path = add_report(archive, root, group_id=11, report_date="2026-12-02", payload=payload)
    path.with_suffix(".md").write_text("# 创意展\n\n## 事件简报\n- A 组改为周五中午提交。\n\n## 分项记录\n- 原安排\n", encoding="utf-8")
    return report_id


def test_editing_validates_facts_neighbours_and_link_ownership():
    bad = dict(STORIES[0], links=[dict(source=1, url="https://example.org/b", label="错位")])
    events = edition([bad, STORIES[0], dict(STORIES[1], sources=[6]), dict(STORIES[2], facts=[9])])
    assert len(events) == 1
    assert events[0]["message_ids"] == ["m1", "m4", "m5"]
    assert events[0]["links"] == []
    assert edition(None) == []
    assert edition([dict(STORIES[0], sources=[1, 77])]) == []
    assert list(source_urls('https://a.example/x。https://b.example/y，https://u:p@a.example')) == [
        'https://a.example/x', 'https://b.example/y']


def test_reading_search_source_and_fallback(reading_client, tmp_path):
    client, archive, config = reading_client
    report_id = seed_report(archive, tmp_path, config, STORIES[:2])
    login(client)
    assert 'data-latest="2026-12-02"' in client.get("/reports").text
    url = "/api/summary-reading?brief=true&all_dates=true"
    points = client.get(url).json()["items"]
    assert len(points) == 3
    assert points[2]["section"] == "主要话题"  # missing editorial fact remains visible
    assert client.get(url + "&focus=action").json()["total"] == 2
    point = client.get(url + "&q=不用重交").json()["items"][0]
    assert point["links"] == [{"url": "https://example.org/a", "label": "提交压缩包"}]
    assert point["source_ids"] == ["m1", "m4", "m5"]
    api = f"/api/reports/daily/{report_id}/related-messages"
    assert client.post(api, json={"source_ids": point["source_ids"]}).json()["related_ids"] == point["source_ids"]
    assert client.post(api, json={"source_ids": ["m1", "m3"]}).status_code == 404
    saved = client.post("/api/bookmarks", json={"kind": "report", "report_kind": "daily",
        "report_id": report_id, "point_key": point["key"]})
    assert saved.is_success
    archive.connection.execute("UPDATE messages SET text='链接已撤回' WHERE msg_id='m1'")
    archive.connection.commit()
    assert not client.get(url).json()["items"][0].get("links")


def test_search_covers_all_pages_before_pagination(reading_client, tmp_path):
    client, archive, config = reading_client
    seed_report(archive, tmp_path, config)
    login(client)
    url = "/api/summary-reading?all_dates=true&brief=true&page_size=1"
    assert client.get(url + "&q=配音").json()["items"][0]["kind"] == "待确认"
    assert client.get(url + "&focus=open").json()["total"] == 1
    assert client.get(url + "&focus=invalid").status_code == 422
    assert client.get(url + "&group_id=22").json()["total"] == 0


def test_highlights_keep_one_lead_per_group_and_do_not_limit_search(reading_client, tmp_path):
    client, archive, config = reading_client
    seed_report(archive, tmp_path, config)
    add_report(archive, tmp_path, group_id=22, report_date="2026-12-02", payload={
        "main_topics": [{"topic": "短片", "summary": "放映场次确定"}]})
    login(client)
    url = "/api/summary-reading?all_dates=true&brief=true&focus=top"
    result = client.get(url).json()
    assert result["available_total"] == 4 and result["total"] == 2
    assert result["items"][0]["group_total"] == 3
    assert client.get(url + "&group_id=11").json()["total"] == 3
    assert client.get(url + "&q=短片").json()["total"] == 2


def test_landing_page_opens_latest_period_and_prefers_same_day_edition(reading_client, tmp_path):
    client, archive, _ = reading_client
    login(client)
    assert 'data-latest="" data-start=""' in client.get("/").text
    _, path = add_report(archive, tmp_path, report_date="2026-11-30")
    archive.record_manual_report(
        group_id=11, start_date="2026-12-01", end_date="2026-12-07",
        detail_mode="adaptive", effective_template="adaptive", input_fingerprint="synthetic",
        source_message_count=2, markdown_path=path.with_suffix(".md"), json_path=path, candidate_ids=[])
    assert 'data-latest="2026-12-07" data-start="2026-12-01"' in client.get("/reports").text
    add_report(archive, tmp_path, report_date="2026-12-07")
    assert 'data-latest="2026-12-07" data-start="2026-12-07"' in client.get("/").text


def test_lost_correction_restores_underlying_items(reading_client, tmp_path):
    client, archive, config = reading_client
    seed_report(archive, tmp_path, config)
    archive.connection.execute("DELETE FROM messages WHERE msg_id='m5'")
    archive.connection.commit()
    login(client)
    items = client.get("/api/summary-reading?brief=true&all_dates=true").json()["items"]
    assert not any(item.get("event", {}).get("title") == STORIES[0]["title"] for item in items)
    assert any(item["text"] == "A 组延至周五中午" and item["status"] == "unverified" for item in items)
    assert any(item["text"] == "创意展 A 组原定周四提交" for item in items)


def test_editor_reunites_a_correction_across_segments_without_erasing_the_extract():
    class AI:
        def chat(self, messages):
            user = messages[1]["content"]
            if user.startswith("{"):
                data = json.loads(user)
                assert [row[0] for row in data["messages"]] == [1, 2, 3]
                assert "周四" in data["messages"][0][-1] and "周五" in data["messages"][2][-1]
                return {"events": [dict(STORIES[0], facts=[1, 2], sources=[1, 3])]}
            result = {**DRAFT, "group_id": 123, "main_topics": [], "announcements": []}
            if "今日消息（" in user and ("[m1|" in user or "[m3|" in user):
                result["announcements"] = [DRAFT["announcements"][0] if "[m1|" in user else
                                           dict(text="周五截止", message_ids=["m3"])]
            return result

    result = summarize(AI(), [source(1, SOURCES[0]), source(2, "占" * 11920), source(3, SOURCES[4])], 60000)
    assert result.segment_count >= 2
    assert result.events[0]["message_ids"] == ["m1", "m3"]
    assert result.response.overview_message_ids == ["m1", "m3"]
    assert len(result.response.announcements) == 2


def test_editor_bounded_split_and_global_packing_do_not_lose_facts():
    class AI:
        def __init__(self):
            self.count = 0

        def chat(self, messages):
            data = json.loads(messages[1]["content"])
            if isinstance(data, list):
                return {"groups": [[1, 33]] + [[i] for i in range(2, 33)]}
            self.count += 1
            if self.count == 1:
                raise AIOutputLimit()
            numbers = [row[0] for row in data["facts"]]
            if 1 in numbers:
                assert 33 in numbers
            return {"events": [dict(STORIES[0], facts=numbers, sources=numbers, links=[])]}

    payload = {**DRAFT, "main_topics": [], "announcements": [
        dict(text=f"安排{i}", message_ids=[f"m{i}"]) for i in range(1, 34)]}
    lines = [_SourceLine(f"m{i}", f"[m{i}|12:00|小林] ", "活动安排") for i in range(1, 34)]
    events = edit_events(AI(), SummaryResponse.model_validate(payload), lines, 8000)
    assert sorted(n for event in events for n in event["facts"]) == list(range(1, 34))
