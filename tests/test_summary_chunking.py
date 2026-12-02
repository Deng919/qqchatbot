import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import httpx

from qq_digest.ai.client import AIClient, AILimitExceeded, AIOutputLimit
from qq_digest.ai_usage import UsageService
from qq_digest.models import NormalizedMessage
from qq_digest.summary import Summarizer


TZ = ZoneInfo("Asia/Shanghai")
START = datetime(2026, 10, 29, tzinfo=TZ)
BUDGET = 1800


def source(index, text):
    return NormalizedMessage(
        msg_id=f"m{index}", group_id=123, sender_qq=10001,
        timestamp=START + timedelta(minutes=index), text=text, collected_at=START,
    )


def response(ids=(), title="保留话题"):
    return {
        "group_id": 123, "overview": "", "overview_message_ids": [],
        "main_topics": [{"topic": title, "summary": title, "message_ids": list(ids)}],
        "conclusions": [], "resources": [], "tasks": [], "open_questions": [],
        "candidates": [],
    }


class RecordingAI:
    def __init__(self, callback=None):
        self.calls = []
        self.callback = callback

    def chat(self, messages):
        self.calls.append(messages)
        if self.callback:
            return self.callback(messages, len(self.calls))
        user = messages[1]["content"]
        ids = re.findall(r"\[(m\d+)\|", user)
        return response(dict.fromkeys(ids))


def summarize(ai, sources, budget=BUDGET):
    return Summarizer(ai=ai, max_context_chars=budget).summarize(
        group_id=123, group_name="测试群", window_start=START,
        window_end=START + timedelta(days=1), messages=sources, timezone=TZ,
    )


def raw_contexts(ai):
    return [call[1]["content"].split("今日消息（", 1)[1].split("：\n", 1)[1]
            for call in ai.calls if "今日消息（" in call[1]["content"]]


def test_oversized_sources_all_reach_ordered_bounded_chunks_and_final_evidence():
    ai = RecordingAI()
    sources = [source(i, f"独立话题{i}：" + str(i) * 800) for i in range(1, 5)]
    result = summarize(ai, list(reversed(sources)))

    contexts = raw_contexts(ai)
    assert len(contexts) >= 2
    assert all(len(context) <= BUDGET for context in contexts)
    delivered = [mid for context in contexts for mid in re.findall(r"\[(m\d+)\|", context)]
    assert delivered == ["m1", "m2", "m3", "m4"]
    assert result.included_message_ids == ("m1", "m2", "m3", "m4")
    assert result.included_messages == result.source_messages == 4
    assert result.discarded_messages == 0
    assert result.context_truncated is False
    assert result.response.main_topics[0].message_ids == ["m1", "m2", "m3", "m4"]
    assert len(ai.calls) == 2 * len(contexts)
    assert all("待合并摘要" not in call[1]["content"] for call in ai.calls)


def test_single_huge_source_preserves_every_character_with_original_id():
    ai = RecordingAI()
    text = "开头问题" + "完整正文" * 1300 + "最后回答"
    result = summarize(ai, [source(1, text)])

    contexts = raw_contexts(ai)
    assert len(contexts) > 1
    assert all(len(context) <= BUDGET for context in contexts)
    assert all(context.startswith("[m1|") for context in contexts)
    assert "".join(context.split("] ", 1)[1] for context in contexts) == text
    assert result.included_message_ids == ("m1",)
    assert result.included_messages == result.source_messages == 1
    assert result.context_truncated is False


def test_batch_and_review_citations_are_restricted_to_current_sources():
    def answer(messages, number):
        ids = re.findall(r"\[(m\d+)\|", messages[1]["content"])
        return response([ids[0], "m3", "invented"])

    result = summarize(RecordingAI(answer), [source(i, str(i) * 1100) for i in range(1, 4)])
    assert result.response.main_topics[0].message_ids == ["m1", "m2", "m3"]


def test_cumulative_output_larger_than_a_request_survives_with_all_candidates():
    def answer(messages, number):
        user = messages[1]["content"]
        ids = re.findall(r"\[(m\d+)\|", user)
        assert "数量上限：" not in messages[0]["content"]
        payload = response(ids, title=f"话题{ids[0]}：{ids[0] * 275}")
        payload["candidates"] = [dict(type="experience", title=f"方法{mid}",
            content="保留完整步骤", reason="复用", message_ids=[mid]) for mid in ids]
        return payload

    ai = RecordingAI(answer)
    result = summarize(ai, [source(i, str(i) * 1100) for i in range(1, 4)])
    assert len(result.response.model_dump_json()) > BUDGET
    assert len(result.response.main_topics) == 3
    assert [item.title for item in result.response.candidates] == ["方法m1", "方法m2", "方法m3"]


def test_review_gets_source_and_current_draft_then_adds_standalone_deadline():
    def answer(messages, number):
        user = messages[1]["content"]
        ids = re.findall(r"\[(m\d+)\|", user)
        payload = response(ids, title="初次提取" if "今日消息（" in user else "复查补充")
        if "今日消息（" not in user and "考试报名" in user:
            assert "初次提取" in user
            payload["announcements"] = [dict(text="考试报名周五截止", message_ids=[ids[0]])]
        return payload
    result = summarize(RecordingAI(answer), [source(1, "考试报名周五截止" + "甲" * 1100),
                                               source(2, "其他讨论" + "乙" * 1100)])
    assert [(item.text, item.message_ids) for item in result.response.announcements] == [
        ("考试报名周五截止", ["m1"])]
    assert sum(item.topic == "初次提取" for item in result.response.main_topics) == 1


@pytest.mark.parametrize("failure_call", [2, 3])
def test_partial_or_review_failure_propagates_without_success(failure_call):
    def answer(messages, number):
        if number == failure_call:
            raise AILimitExceeded("调用预算已用尽")
        return response(re.findall(r"\[(m\d+)\|", messages[1]["content"]))

    ai = RecordingAI(answer)
    with pytest.raises(AILimitExceeded, match="预算"):
        summarize(ai, [source(i, str(i) * 1100) for i in (1, 2, 3)])
    assert len(ai.calls) == failure_call


def test_parseable_provider_truncation_splits_source_and_preserves_both_halves():
    calls = []
    def transport(request):
        ids = re.findall(r"\[(m\d+)\|", json.loads(request.content)["messages"][1]["content"])
        calls.append(ids)
        first = len(calls) == 1
        payload = response(ids[:1] if first else ids, title="被截断" if first else "完整")
        return httpx.Response(200, json={"choices": [{"finish_reason": "length" if first else "stop",
            "message": {"content": json.dumps(payload)}}]})

    with_client = AIClient(base_url="https://api.example.com", api_key="test", model="test",
                           transport=httpx.MockTransport(transport), max_retries=1)
    try:
        result = summarize(with_client, [source(1, "公告甲"), source(2, "公告乙")])
    finally:
        with_client.close()
    assert calls[0] == ["m1", "m2"]
    assert ["m1"] in calls and ["m2"] in calls
    assert [item.topic for item in result.response.main_topics] == ["完整"]
    assert result.response.main_topics[0].message_ids == ["m1", "m2"]


def test_small_input_retains_single_call_path():
    ai = RecordingAI()
    result = summarize(ai, [source(1, "完整公告")])
    assert len(ai.calls) == 1
    assert result.included_message_ids == ("m1",)
    assert result.context_truncated is False


def test_missing_citation_gets_one_citation_only_repair():
    def answer(messages, number):
        if number == 1:
            return response([])
        assert "仅修复引用" in messages[1]["content"]
        assert "真实完整公告" in messages[1]["content"]
        return response(["m1"])

    ai = RecordingAI(answer)
    result = summarize(ai, [source(1, "真实完整公告")])
    assert result.response.main_topics[0].message_ids == ["m1"]
    assert len(ai.calls) == 2


@pytest.mark.parametrize("bad_repair", ["changed_text", "invalid_id", "still_missing"])
def test_citation_repair_rejects_changed_claim_or_unverified_source(bad_repair):
    def answer(messages, number):
        if number == 1 or bad_repair == "still_missing":
            return response([])
        return response(["made-up"] if bad_repair == "invalid_id" else ["m1"],
                        title="擅自改变正文" if bad_repair == "changed_text" else "保留话题")

    ai = RecordingAI(answer)
    with pytest.raises(ValueError, match="引用|正文"):
        summarize(ai, [source(1, "真实完整公告")])
    assert len(ai.calls) == 2


def test_legacy_generated_string_claim_is_repaired_without_changing_text():
    def answer(messages, number):
        payload = response(["m1"])
        payload["conclusions"] = ["采用方案A"] if number == 1 else [dict(text="采用方案A", message_ids=["m1"])]
        return payload

    ai = RecordingAI(answer)
    result = summarize(ai, [source(1, "讨论后确认采用方案A")])
    assert result.response.conclusions[0].text == "采用方案A"
    assert result.response.conclusions[0].message_ids == ["m1"]
    assert len(ai.calls) == 2


def test_citation_repair_respects_provider_budget_error():
    def answer(messages, number):
        if number == 2:
            raise AILimitExceeded("修复调用预算已用尽")
        return response([])

    ai = RecordingAI(answer)
    with pytest.raises(AILimitExceeded, match="修复调用预算"):
        summarize(ai, [source(1, "真实完整公告")])
    assert len(ai.calls) == 2


def test_citation_repair_cannot_move_existing_references_between_claims():
    def answer(messages, number):
        payload = response(["m1"] if number == 1 else ["m2"])
        payload["main_topics"].extend([
            dict(topic="第二主题", summary="第二内容", message_ids=["m2"] if number == 1 else ["m1", "m2"]),
            dict(topic="缺引用主题", summary="待补来源", message_ids=[] if number == 1 else ["m1"]),
        ])
        return payload

    ai = RecordingAI(answer)
    with pytest.raises(ValueError, match="引用|来源"):
        summarize(ai, [source(1, "第一公告"), source(2, "第二公告")])
    assert len(ai.calls) == 2


def test_early_and_late_updates_retain_independent_citations():
    def answer(messages, number):
        ids = re.findall(r"\[(m\d+)\|", messages[1]["content"])
        title = "最初安排：周四发布" if ids == ["m1"] else "后续更正：周五发布"
        return response(ids, title=title)

    result = summarize(RecordingAI(answer), [source(1, "先定周四" + "甲" * 1100),
                                               source(2, "改为周五" + "乙" * 1100)])
    assert [item.topic for item in result.response.main_topics] == [
        "最初安排：周四发布", "后续更正：周五发布"]
    assert [item.message_ids for item in result.response.main_topics] == [["m1"], ["m2"]]


def test_exact_duplicate_claims_combine_all_real_sources():
    result = summarize(RecordingAI(), [source(i, str(i) * 1100) for i in (1, 2)])
    assert len(result.response.main_topics) == 1
    assert result.response.main_topics[0].message_ids == ["m1", "m2"]


@pytest.mark.parametrize("mode", ["chunks", "repair", "failed_repair"])
def test_every_stage_uses_existing_provider_usage_accounting(tmp_path, mode):
    usage = UsageService(tmp_path / "usage.sqlite", now=lambda: START)
    usage.update(10, [], 0)
    calls = []
    delegate = RecordingAI()

    def transport(request):
        messages = json.loads(request.content)["messages"]
        calls.append(messages)
        if mode == "chunks":
            payload = delegate.chat(messages)
        else:
            payload = response(["m1"] if len(calls) == 2 and mode == "repair" else [])
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(payload)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 30},
        })

    ai = AIClient(base_url="https://api.example.com", api_key="test", model="test",
                  transport=httpx.MockTransport(transport), usage_service=usage)
    try:
        sources = [source(i, str(i) * 1100) for i in (1, 2)] if mode == "chunks" else [source(1, "完整公告")]
        if mode == "failed_repair":
            with pytest.raises(ValueError, match="引用"):
                summarize(ai, sources)
        else:
            summarize(ai, sources)
    finally:
        ai.close()
    snapshot = usage.snapshot()
    assert snapshot["calls"] == len(calls) == (4 if mode == "chunks" else 2)
    assert snapshot["failed"] == {"chunks": 0, "repair": 1, "failed_repair": 2}[mode]
    assert snapshot["successful"] == {"chunks": 4, "repair": 1, "failed_repair": 0}[mode]


def test_unrecoverable_short_response_truncation_is_not_published_or_counted_as_success(tmp_path):
    usage = UsageService(tmp_path / "usage.sqlite", now=lambda: START)
    sent = []

    def transport(request):
        sent.append(request)
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "length", "message": {
                "content": json.dumps(response(["m1"], title="不完整"))}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 80},
        })

    ai = AIClient(base_url="https://api.example.com", api_key="test", model="test",
                  transport=httpx.MockTransport(transport), usage_service=usage)
    try:
        with pytest.raises(AIOutputLimit, match="单条消息"):
            summarize(ai, [source(1, "单条通知周五截止")])
    finally:
        ai.close()
    assert len(sent) == 1
    assert usage.snapshot()["failed"] == 1
    assert usage.snapshot()["successful"] == 0


def test_truncated_review_keeps_the_validated_draft_and_checks_both_subparts():
    calls = []

    def transport(request):
        prompt = json.loads(request.content)["messages"][1]["content"]
        ids = re.findall(r"\[(m\d+)\|", prompt)
        review = "本段原消息：" in prompt
        calls.append((review, ids))
        payload = response(ids, title="已校验的初稿")
        if review and ids != ["m1","m2"]:
            payload["main_topics"] = []
            payload["announcements"] = [dict(text=f"复查补充 {mid}", message_ids=[mid]) for mid in ids]
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "length" if review and ids == ["m1","m2"] else "stop",
            "message": {"content": json.dumps(payload)},
        }]})

    ai = AIClient(base_url="https://api.example.com", api_key="test", model="test",
                  transport=httpx.MockTransport(transport), max_retries=1)
    try:
        result = summarize(ai, [source(i, str(i) * 800) for i in range(1,4)])
    finally:
        ai.close()
    assert calls.count((False, ["m1","m2"])) == 1
    assert [(item.text, item.message_ids) for item in result.response.announcements] == [
        ("复查补充 m1", ["m1"]), ("复查补充 m2", ["m2"]), ("复查补充 m3", ["m3"])]
    assert result.response.main_topics[0].message_ids == ["m1","m2","m3"]
