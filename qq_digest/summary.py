from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, BaseModel, Field, ValidationError, ValidationInfo, field_validator

from .models import NormalizedMessage
from .preprocessing import Preprocessor
from .prompt_builder import build_system_prompt, build_user_prompt
from .ai.client import AIOutputLimit, reject_response
from .sender_identity import sender_fields
from .event_brief import edit_events


def _normalize_message_ids(value):
    if value is None:
        return []
    if not isinstance(value, list):
        return value
    return [
        str(message_id)
        if isinstance(message_id, int) and not isinstance(message_id, bool)
        else message_id
        for message_id in value
    ]


def _normalize_text(value):
    return "" if value is None else value


class EvidenceItem(BaseModel):
    message_ids: list[str] = Field(default_factory=list)

    @field_validator("message_ids", mode="before")
    @classmethod
    def normalize_message_ids(cls, value):
        return _normalize_message_ids(value)


class Topic(EvidenceItem):
    topic: str
    summary: str


class Resource(EvidenceItem):
    title: str
    url: str = Field(default="", validation_alias=AliasChoices("url", "link"))
    description: str = ""

    _normalize_text_fields = field_validator("title", "url", "description", mode="before")(_normalize_text)


class TaskOutput(EvidenceItem):
    owner: str
    description: str
    deadline: str = ""

    _normalize_text_fields = field_validator("owner", "description", "deadline", mode="before")(_normalize_text)


class CandidateOutput(BaseModel):
    type: str
    title: str
    link: str = ""
    content: str = ""
    reason: str
    message_ids: list[str] = Field(default_factory=list)

    _normalize_text_fields = field_validator("title", "link", "content", "reason", mode="before")(_normalize_text)

    @field_validator("message_ids", mode="before")
    @classmethod
    def normalize_integer_message_ids(cls, value):
        return _normalize_message_ids(value)

    @field_validator("type")
    @classmethod
    def validate_type(cls, value: str) -> str:
        if value not in {"resource", "experience"}:
            raise ValueError("candidate.type 只支持 resource 或 experience")
        return value


class CitedText(EvidenceItem):
    text: str


_CLAIM_FIELDS = (
    "main_topics", "announcements", "conclusions", "resources", "tasks", "open_questions", "candidates",
)
_SOURCE_BATCH_CHARS = 12000
_MAX_SPLIT_DEPTH = 6


class SummaryResponse(BaseModel):
    group_id: int
    overview: str = ""
    overview_message_ids: list[str] = Field(default_factory=list)
    main_topics: list[Topic]
    announcements: list[CitedText] = Field(default_factory=list)
    conclusions: list[str | CitedText]
    resources: list[Resource]
    tasks: list[TaskOutput]
    open_questions: list[str | CitedText]
    candidates: list[CandidateOutput]

    @field_validator("overview_message_ids", mode="before")
    @classmethod
    def normalize_overview_message_ids(cls, value):
        return _normalize_message_ids(value)

    @field_validator("conclusions", "open_questions", mode="before")
    @classmethod
    def normalize_known_wrapped_text(
        cls, value: object, info: ValidationInfo
    ) -> object:
        if not isinstance(value, list):
            return value
        key = "description" if info.field_name == "conclusions" else "question"
        return [
            item[key]
            if isinstance(item, dict)
            and set(item) == {key}
            and isinstance(item[key], str)
            else item
            for item in value
        ]


@dataclass(frozen=True)
class SummaryResult:
    response: SummaryResponse
    deterministic: dict[str, list[str]]
    context_chars: int
    context_truncated: bool = False
    source_messages: int = 0
    included_messages: int = 0
    discarded_messages: int = 0
    included_message_ids: tuple[str, ...] = ()
    segment_count: int = 1
    events: tuple[dict, ...] = ()


@dataclass(frozen=True)
class ContextWindow:
    text: str
    chars: int
    truncated: bool
    source_messages: int
    included_messages: int
    discarded_messages: int
    included_message_ids: tuple[str, ...] = ()


def build_context_window(
    messages: list[NormalizedMessage],
    max_chars: int,
    cleaned_text_by_index: dict[int, str] | None = None,
) -> ContextWindow:
    lines: list[tuple[str, str]] = []
    for index, message in enumerate(messages):
        if cleaned_text_by_index is not None and index not in cleaned_text_by_index:
            continue
        sender = sender_fields({'sender_qq': message.sender_qq, 'content_json': message.content_json}).get('sender_label') or message.sender_qq or "unknown"
        timestamp = message.timestamp.strftime("%Y-%m-%d %H:%M")
        if cleaned_text_by_index is None:
            text = message.text.strip() or message.raw_digest.strip() or message.message_type
        else:
            text = cleaned_text_by_index[index]
        lines.append((message.msg_id, f"[{message.msg_id}|{timestamp}|{sender}] {text}"))
    context = "\n".join(line for _, line in lines)
    if len(context) <= max_chars:
        return ContextWindow(
            text=context,
            chars=len(context),
            truncated=False,
            source_messages=len(messages),
            included_messages=len(lines),
            discarded_messages=len(messages) - len(lines),
            included_message_ids=tuple(message_id for message_id, _ in lines),
        )
    selected: list[tuple[str, str]] = []
    total = 0
    for item in reversed(lines):
        _, line = item
        line_length = len(line) + (1 if selected else 0)
        if len(line) > max_chars:
            continue
        if total + line_length > max_chars:
            break
        selected.append(item)
        total += line_length
    selected.reverse()
    text = "\n".join(line for _, line in selected)
    return ContextWindow(
        text=text,
        chars=len(text),
        truncated=True,
        source_messages=len(messages),
        included_messages=len(selected),
        discarded_messages=len(messages) - len(lines),
        included_message_ids=tuple(message_id for message_id, _ in selected),
    )


def build_context(messages: list[NormalizedMessage], max_chars: int) -> str:
    return build_context_window(messages, max_chars).text


@dataclass(frozen=True)
class _SourceLine:
    message_id: str
    prefix: str
    text: str

    def render(self) -> str:
        return self.prefix + self.text


def _source_batches(messages, cleaned_text_by_index, max_chars):
    """Pack the full cleaned source in order, keeping original IDs on continuations."""
    batch = []
    size = 0
    for index, message in enumerate(messages):
        if index not in cleaned_text_by_index:
            continue
        sender = sender_fields({
            "sender_qq": message.sender_qq, "content_json": message.content_json,
        }).get("sender_label") or message.sender_qq or "unknown"
        label = " ".join(str(sender).split())
        prefix = f"[{message.msg_id}|{message.timestamp:%Y-%m-%d %H:%M}|{label}] "
        available = max_chars - len(prefix)
        if available <= 0:
            raise ValueError("摘要上下文预算不足以容纳消息来源标识，无法完整处理")
        text = cleaned_text_by_index[index]
        for offset in range(0, len(text), available):
            line = _SourceLine(message.msg_id, prefix, text[offset:offset + available])
            length = len(prefix) + len(line.text)
            if batch and size + 1 + length > max_chars:
                yield batch
                batch, size = [], 0
            size += length + bool(batch)
            batch.append(line)
    if batch:
        yield batch


def _split_batch(batch, depth):
    if depth >= _MAX_SPLIT_DEPTH:
        raise AIOutputLimit("摘要分段达到重试次数，请缩小时间范围后重试")
    if len(batch) > 1:
        middle = len(batch) // 2
        return batch[:middle], batch[middle:]
    line = batch[0]
    if len(line.text) < 256:
        raise AIOutputLimit("单条消息仍达到 AI 输出上限，未发布不完整摘要")
    middle = len(line.text) // 2
    return (
        [_SourceLine(line.message_id, line.prefix, line.text[:middle])],
        [_SourceLine(line.message_id, line.prefix, line.text[middle:])],
    )


def _claim_content(response):
    """Canonical content for citation-only repair, including legacy text claims."""
    content = response.model_dump()
    content.pop("overview_message_ids")
    for field in _CLAIM_FIELDS:
        content[field] = [
            {key: value for key, value in item.items() if key != "message_ids"}
            if isinstance(item, dict) else {"text": item}
            for item in content[field]
        ]
    return content


def _missing_citations(response):
    if response.overview.strip() and not response.overview_message_ids:
        return True
    for field in _CLAIM_FIELDS:
        for item in getattr(response, field):
            if isinstance(item, str):
                if item.strip():
                    return True
            elif not item.message_ids and any(
                value.strip() for key, value in item.model_dump().items()
                if key not in {"message_ids", "type"} and isinstance(value, str)
            ):
                return True
    return False


def _preserves_claim_citations(before, after):
    if not set(before.overview_message_ids).issubset(after.overview_message_ids):
        return False
    for field in _CLAIM_FIELDS:
        for original, repaired in zip(getattr(before, field), getattr(after, field), strict=True):
            if isinstance(original, EvidenceItem | CandidateOutput) and not set(original.message_ids).issubset(getattr(repaired, "message_ids", [])):
                return False
    return True


def _deduplicate_response(response):
    updates = {}
    for field in _CLAIM_FIELDS:
        unique = {}
        for item in getattr(response, field):
            content = item if isinstance(item, str) else item.model_dump(exclude={"message_ids"})
            key = json.dumps(content, ensure_ascii=False, sort_keys=True)
            if key in unique and not isinstance(item, str):
                previous = unique[key]
                item = item.model_copy(update={
                    "message_ids": list(dict.fromkeys(previous.message_ids + item.message_ids)),
                })
            unique[key] = item
        updates[field] = list(unique.values())
    return response.model_copy(update=updates)


def _validated_response(raw, group_id, allowed_ids):
    try:
        response = SummaryResponse.model_validate(raw)
    except ValidationError as exc:
        reject_response(raw)
        raise ValueError(f"AI响应结构无效: {exc}") from exc
    if response.group_id != group_id:
        reject_response(raw)
        raise ValueError("AI响应 group_id 不匹配")

    def valid_ids(ids):
        return list(dict.fromkeys(mid for mid in ids if mid in allowed_ids))

    updates = {"overview_message_ids": valid_ids(response.overview_message_ids)}
    for field in _CLAIM_FIELDS:
        items = []
        for item in getattr(response, field):
            if isinstance(item, EvidenceItem | CandidateOutput):
                item = item.model_copy(update={"message_ids": valid_ids(item.message_ids)})
            items.append(item)
        updates[field] = items
    return response.model_copy(update=updates)


class Summarizer:
    """按 docs/ai 规范动态组装 prompt 的摘要生成器。"""

    def __init__(self, *, ai, max_context_chars: int):
        self.ai = ai
        self.max_context_chars = max_context_chars
        self.preprocessor = Preprocessor()

    def _generate(
        self, *, system_prompt, user_prompt, group_id, allowed_ids, evidence,
    ):
        raw = self.ai.chat([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ])
        response = _validated_response(raw, group_id, allowed_ids)
        if _missing_citations(response):
            reject_response(raw)
            repair_evidence = json.dumps(
                {"summary": response.model_dump(), "evidence": evidence},
                ensure_ascii=False, separators=(",", ":"),
            )
            if len(repair_evidence) > self.max_context_chars:
                raise ValueError("摘要缺少真实引用，完整引用修复证据超过上下文预算；请提高上限后重试")
            raw = self.ai.chat([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": (
                    f"群ID: {group_id}\n"
                    "仅修复引用：为 summary 中缺少来源的实质条目补充实际 evidence 支持的 message_ids；"
                    "不得改变、增加、删除或重排任何正文、条目及其他字段。"
                    "旧字符串结论或问题可转为 {text, message_ids}，text 必须逐字不变。"
                    "只允许引用本次 evidence 实际提供的来源 ID，不确定则留空，不能猜测。"
                    "已有合法引用应保留。返回完整同结构 JSON。\n引用修复输入：\n" + repair_evidence
                )},
            ])
            repaired = _validated_response(raw, group_id, allowed_ids)
            if _claim_content(response) != _claim_content(repaired):
                reject_response(raw)
                raise ValueError("AI引用修复改变了正文，未生成报告")
            if _missing_citations(repaired) or not _preserves_claim_citations(response, repaired):
                reject_response(raw)
                raise ValueError("AI引用修复后仍缺少合法来源，未生成报告")
            response = repaired
        return _deduplicate_response(response)

    def _check_omissions(self, batch, draft, system_prompt, depth=0):
        evidence = "\n".join(line.render() for line in batch)
        ids = {line.message_id for line in batch}
        prompt = (
            f"群ID: {draft.group_id}\n"
            "逐条对照本段原消息和已提取条目，只返回遗漏的实质事项。"
            "重点核对单条公告、报名、原文中的时间和入口、更正、风险和独立讨论。"
            "如果已有条目漏了时间或链接，可补充一条有来源的说明。"
            "保留群内说法的归属与不确定性。不要改写或重复已有条目。"
            "overview 留空，其他字段沿用结构，没有遗漏的字段返回空数组。\n"
            f"已提取条目：\n{draft.model_dump_json()}\n本段原消息：\n{evidence}"
        )
        try:
            return [self._generate(
                system_prompt=system_prompt, user_prompt=prompt, group_id=draft.group_id,
                allowed_ids=ids, evidence=evidence,
            )]
        except AIOutputLimit:
            return [
                result for half in _split_batch(batch, depth)
                for result in self._check_omissions(half, draft, system_prompt, depth + 1)
            ]

    @staticmethod
    def _assemble(group_id, parts):
        fields = {name: [] for name in _CLAIM_FIELDS}
        for part in parts:
            for name in _CLAIM_FIELDS:
                fields[name].extend(getattr(part, name))
            covered = {mid for name in _CLAIM_FIELDS if name != "candidates"
                       for claim in getattr(part, name) for mid in getattr(claim, "message_ids", ())}
            if part.overview.strip() and set(part.overview_message_ids) - covered:
                fields["main_topics"].append(Topic(
                    topic="群聊概况", summary=part.overview, message_ids=part.overview_message_ids,
                ))
        return _deduplicate_response(SummaryResponse(group_id=group_id, **fields))

    def summarize(
        self,
        *,
        group_id: int,
        group_name: str,
        category: str = "general",
        keywords: list[str] | None = None,
        window_start: datetime,
        window_end: datetime,
        messages: list[NormalizedMessage],
        timezone: ZoneInfo,
        knowledge_base: str = "",
        background_messages=(),
    ) -> SummaryResult:
        if any(message.group_id != group_id for message in messages):
            raise ValueError("摘要消息不属于当前群聊")
        if any(message.timestamp.tzinfo is None for message in messages):
            raise ValueError("消息时间必须带时区")
        local_messages = [
            message.model_copy(update={"timestamp": message.timestamp.astimezone(timezone)})
            for message in sorted(messages, key=lambda item: item.timestamp)
        ]
        source_texts = [
            message.text.strip() or message.raw_digest.strip() or message.message_type
            for message in local_messages
        ]
        cleaned = self.preprocessor.process(source_texts)
        cleaned_text_by_index = dict(
            zip(cleaned.kept_indexes, cleaned.cleaned_lines, strict=True)
        )
        batches = list(_source_batches(
            local_messages, cleaned_text_by_index, min(self.max_context_chars, _SOURCE_BATCH_CHARS),
        ))
        if not batches:
            raise ValueError("清洗后没有可用于摘要的消息")
        deterministic = {"links": cleaned.links, "files": cleaned.files, "todos": cleaned.todos}
        report_date = window_start.astimezone(timezone).date().isoformat()
        system_prompt = build_system_prompt(category)
        source_ids = {message.msg_id for message in messages}
        parts = []
        extracted_batches = 0

        def extract(batch, segmented, depth=0):
            nonlocal extracted_batches
            evidence = "\n".join(line.render() for line in batch)
            ids = {line.message_id for line in batch}
            prompt = build_user_prompt(
                group_id=group_id, group_name=group_name, category=category,
                report_date=report_date, window_start=window_start.isoformat(),
                window_end=window_end.isoformat(), message_count=len(ids),
                source_message_count=len(source_ids), discarded_message_count=cleaned.discarded_count,
                context=evidence, deterministic={} if segmented else deterministic,
                keywords=keywords, knowledge_base=knowledge_base, context_truncated=False,
            )
            if segmented:
                prompt = prompt.replace("数据质量: 上下文完整。", (
                    "数据质量: 当前是按时间排列的分段。其他段会另行整理，"
                    "同一条长消息可能分段，引用仍用原消息 ID。"
                ), 1)
            try:
                draft = self._generate(
                    system_prompt=system_prompt, user_prompt=prompt,
                    group_id=group_id, allowed_ids=ids, evidence=evidence,
                )
            except AIOutputLimit:
                for half in _split_batch(batch, depth):
                    extract(half, True, depth + 1)
                return
            extracted_batches += 1
            parts.append(draft)
            if segmented:
                parts.extend(self._check_omissions(batch, draft, system_prompt))

        for batch in batches:
            extract(batch, len(batches) > 1)
        response = parts[0] if extracted_batches == 1 else self._assemble(group_id, parts)
        lines = [line for batch in batches for line in batch]
        background_lines = []
        if background_messages:
            lower = window_start - timedelta(days=3)
            earlier = [
                m.model_copy(update={"timestamp": m.timestamp.astimezone(timezone)})
                for m in background_messages
                if m.group_id == group_id and lower <= m.timestamp < window_start and m.msg_id not in source_ids
            ]
            earlier.sort(key=lambda m: m.timestamp)
            texts = {i: text for i, m in enumerate(earlier)
                     if len(m.text or "") <= 1500 and (text := self.preprocessor.clean_line(m.text or ""))}
            background_lines = [line for batch in _source_batches(earlier, texts, _SOURCE_BATCH_CHARS)
                                for line in batch]
        events = edit_events(self.ai, response, lines, self.max_context_chars,
                             background_lines=background_lines)
        if events:
            lead = events[0]
            response = response.model_copy(update={
                "overview": lead["title"] + "。" + lead["action"] if lead["action"] else lead["title"],
                "overview_message_ids": lead["message_ids"],
            })
        included_ids = tuple(dict.fromkeys(line.message_id for line in lines))
        return SummaryResult(
            response=response,
            deterministic=deterministic,
            context_chars=sum(sum(len(line.render()) for line in batch) + len(batch) - 1 for batch in batches),
            context_truncated=False,
            source_messages=len(source_ids),
            included_messages=len(included_ids),
            discarded_messages=len(source_ids - set(included_ids)),
            included_message_ids=included_ids,
            segment_count=extracted_batches,
            events=tuple(events),
        )
