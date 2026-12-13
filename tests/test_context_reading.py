"""Cross-thread and cross-day reading. All fixtures are invented."""
import json
from datetime import timedelta

from qq_digest.ai.client import AIError
from qq_digest.archive import Archive
from qq_digest.event_brief import edit_events
from qq_digest.manual_summary import ManualSummaryRequest, ManualSummaryService
from qq_digest.models import GroupConfig
from qq_digest.report_sources import load_verified_report_sources
from qq_digest.summary import SummaryResponse, _SourceLine
from tests.test_summary_chunking import START, TZ, response, source


def story(**kwargs):
    return dict(dict(facts=[1], sources=[1], title="缓存仍需排查", body="暂时缓解。",
                     priority="重点", kind="进展"), **kwargs)


def test_reopen_far_reply_by_alias_then_correct_a_single_fact():
    rows = ["蓝鹭渲染器暂时正常了。"] + ["周末大家还去聚餐吗" * 4] * 200
    rows.extend(["旧模块叫青瓦，四小时后从 2GB 到 9GB。", "关闭缓存稳定了，但渲染慢三成。"])
    lines = [_SourceLine(f"m{i}", f"[m{i}|12:00|测试] ", text) for i, text in enumerate(rows, 1)]

    class Editor:
        def chat(self, messages):
            body = messages[1]["content"]
            assert len(body) <= 5000
            data = json.loads(body)
            shown = {row[0] for row in data["messages"]}
            if "draft" not in data:
                assert 202 not in shown
                return {"events": [story(title="已经修好")], "lookup": ["青瓦"]}
            assert {1, 202, 203} <= shown and len(shown) < len(lines)
            assert data["draft"][0]["title"] == "已经修好"
            return {"events": [story(sources=[1, 202, 203], body="关闭缓存稳定了，但渲染慢三成。")]}

    result = edit_events(Editor(), SummaryResponse.model_validate(response(["m1"], "蓝鹭渲染器")), lines, 5000)
    assert result[0]["reviewed"] and result[0]["title"] == "缓存仍需排查"
    assert result[0]["message_ids"] == ["m1", "m202", "m203"]


def test_reviewer_can_reject_draft_and_cannot_invent_references():
    lines = [_SourceLine(f"m{i}", "[来源|时间|名字] ", "讨论") for i in range(1, 10)]
    for action in ("failure", "forged", "old", "empty"):
        class Editor:
            def chat(self, messages):
                if "draft" not in json.loads(messages[1]["content"]):
                    return {"events": [story(title="已解决")]}
                if action == "failure":
                    raise AIError("review unavailable")
                if action == "empty":
                    return {"events": []}
                return {"events": [story(sources=[1, 99] if action == "forged" else [1, -1])]}
        draft = SummaryResponse.model_validate(response(["m1"]))
        assert edit_events(Editor(), draft, lines, 5000) == []
        assert draft.main_topics[0].message_ids == ["m1"]


def test_background_is_explicit_group_scoped_separate_and_rechecked(tmp_path):
    class Editor:
        def __init__(self):
            self.saw_prior = False

        def chat(self, messages):
            body = messages[1]["content"]
            assert "其他群" not in body and "过期" not in body
            if not body.startswith("{"):
                assert "上次测量" not in body
                return response(["m1"], "蓝鹭渲染器")
            data = json.loads(body)
            if "history" in data:
                self.saw_prior = True
                assert len(data["history"]) == 1 and "上次测量" in data["history"][0][2]
                return {"events": [story(background=[data["history"][0][0]])]}
            return {"events": [story()]}

    ar = Archive.open(tmp_path / "archive.sqlite")
    try:
        ar.upsert_groups([GroupConfig(group_id=123, name="试验组"), GroupConfig(group_id=124, name="其他组")])
        ar.ingest([source(1, "蓝鹭渲染器暂时正常了"), source(2, "不知道能持续多久"),
                   source(-48, "蓝鹭渲染器上次测量仍有问题"),
                   source(-49, "蓝鹭渲染器其他群").model_copy(update={"group_id": 124}),
                   source(-4321, "蓝鹭渲染器过期")])
        editor = Editor()
        service = ManualSummaryService(archive=ar, ai_client=editor, report_dir=tmp_path / "reports",
            max_context_chars=6000, timezone_name=TZ.key, single_day_as_daily=True)
        req = ManualSummaryRequest([123], START.date(), START.date())
        assert service.run(req).created_reports and not editor.saw_prior
        past = ManualSummaryRequest([123], START.date(), START.date(), include_background=True)
        assert service.run(past).created_reports and editor.saw_prior
        assert service.run(past).reused_reports
        day = START.date().isoformat()
        row = ar.report_for(123, day)

        def read():
            return next(r for r in load_verified_report_sources(ar.connection, row["json_path"],
                group_id=123, start_date=day, end_date=day, timezone_name=TZ.key, include_speakers=True)
                if r.get("event"))

        item = read()
        assert item["source_ids"] == ["m1"] and item["status"] == "cited"
        assert len(item["event"]["background"]) == 1
        assert "上次测量" in item["event"]["background"][0]["text"]
        ar.connection.execute("DELETE FROM messages WHERE msg_id='m-48'")
        ar.connection.commit()
        assert read()["status"] == "unverified"
    finally:
        ar.close()


def test_consequential_result_can_outrank_routine_notice():
    class Editor:
        def chat(self, messages):
            return {"events": [story(kind="通知", priority="补充"), story(facts=[2], sources=[2])]}
    data = response(["m1"])
    data["main_topics"].append(dict(topic="复现", summary="仍待查", message_ids=["m2"]))
    lines = [_SourceLine(f"m{i}", "[来源|时间|名字] ", "讨论") for i in (1, 2)]
    result = edit_events(Editor(), SummaryResponse.model_validate(data), lines, 6000)
    assert [e["kind"] for e in result] == ["进展", "通知"]
