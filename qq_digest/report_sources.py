from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

from .sender_identity import sender_fields
from .preprocessing import is_internal_qq_url, normalize_url


def source_urls(text):
    """Only web destinations actually present in the cited message may become links."""
    for match in re.findall(r'''https?://[^\s<>()"'，。！？；、【】「」]+''', text):
        url = normalize_url(match)
        try:
            parts = urlsplit(url)
            if (parts.hostname and not parts.username and not parts.password and "\\" not in url
                    and not is_internal_qq_url(url)):
                _ = parts.port
                yield url
        except ValueError:
            continue


_PROTECTED_TEXT = re.compile(r"https?://[^\s，。；、！？]+|`[^`\n]*`|「[^」\n]*」|『[^』\n]*』")
_CITATION = re.compile(r"\s+〔原消息：([^〕]+)〕\s*$")
_ATTRIBUTION = (
    r"[ 	]*(?:[：:]|(?:也|还|又|则|进一步|随后|明确)?"
    r"(?:说(?!明|法|服)|表示|提出|提到|建议|认为|指出|回复|回应|解释|提醒|补充|确认|询问|反馈|分享|发布|提供|澄清|总结|"
    r"强调|介绍|质疑|同意|反对|承诺|负责|决定|发现|报告|通知))"
)


def quote_report_speakers(text: str, names) -> str:
    names = sorted({name for name in names if name and not set(name).intersection("「」『』")},
                   key=len, reverse=True)
    if not names:
        return text
    quoted_name = "|".join(re.escape(name) for name in names)
    speaker = re.compile(
        rf"(?:(?<!\w)|(?<=[据由])|(?<=随后)|(?<=其中))({quoted_name})(?={_ATTRIBUTION})"
    )
    parts = []
    start = 0
    for protected in _PROTECTED_TEXT.finditer(text):
        parts.append(speaker.sub(r"「\1」", text[start:protected.start()]))
        parts.append(protected.group())
        start = protected.end()
    parts.append(speaker.sub(r"「\1」", text[start:]))
    return "".join(parts)


def quote_report_markdown(markdown: str, items: list[dict]) -> str:
    names_by_id = {msg_id: name for item in items for msg_id, name in item["source_speakers"].items()}
    if not names_by_id:
        return markdown
    lines = []
    in_code = False
    for line in markdown.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        citation = None if in_code else _CITATION.search(line)
        if citation:
            names = [names_by_id.get(msg_id) for msg_id in citation.group(1).split("、")]
            line = quote_report_speakers(line[:citation.start()], names) + line[citation.start():]
        lines.append(line)
    return "".join(lines)


def extract_report_sources(payload: dict[str, Any]) -> list[dict[str, object]] | None:
    """Build display rows from a report's validated per-claim message references.

    Older reports have no evidence_version and must not gain guessed citations.
    """
    if payload.get("evidence_version") != 1:
        return None

    items: list[dict[str, object]] = []

    def add(section: str, text: object, message_ids: object) -> None:
        if not isinstance(text, str) or not text.strip():
            return
        ids = list(dict.fromkeys(
            value for value in message_ids
            if isinstance(value, str) and value.strip()
        )) if isinstance(message_ids, list) else []
        items.append({
            "section": section,
            "text": text.strip(),
            "source_ids": ids,
            "status": "cited" if ids else "unverified",
        })

    add("今日概览", payload.get("overview"), payload.get("overview_message_ids"))
    announcements = payload.get("announcements")
    for row in announcements if isinstance(announcements, list) else ():
        if isinstance(row, dict):
            add("通知与截止时间", row.get("text"), row.get("message_ids"))
    for row in payload.get("main_topics", []):
        if isinstance(row, dict):
            title = row.get("topic", "")
            summary = row.get("summary", "")
            add("主要话题", f"{title}：{summary}" if summary else title, row.get("message_ids"))
    for row in payload.get("conclusions", []):
        add("重要结论", row.get("text") if isinstance(row, dict) else row,
            row.get("message_ids") if isinstance(row, dict) else [])
    for row in payload.get("resources", []):
        if isinstance(row, dict):
            title = row.get("title", "")
            description = row.get("description", "")
            url = row.get("url", "")
            text = f"{title}：{description}" if description else str(title)
            if url:
                text += f" · {url}"
            add("资源与链接", text, row.get("message_ids"))
    for row in payload.get("tasks", []):
        if isinstance(row, dict):
            text = f"{row.get('owner', '')}：{row.get('description', '')}"
            if row.get("deadline"):
                text += f"（{row['deadline']}）"
            add("任务或承诺", text, row.get("message_ids"))
    for row in payload.get("open_questions", []):
        add("未解决问题或争议", row.get("text") if isinstance(row, dict) else row,
            row.get("message_ids") if isinstance(row, dict) else [])
    facts = [item for item in items if item["section"] != "今日概览"]
    used = set()
    events = payload.get("events")
    for event in events if isinstance(events, list) else ():
        if not isinstance(event, dict):
            continue
        indexes = event.get("facts")
        if (not isinstance(indexes, list) or not indexes or
                any(type(i) is not int or i < 1 or i > len(facts) or i in used for i in indexes)):
            continue
        title, body, action = (event.get(key, "") for key in ("title", "body", "action"))
        if (not all(isinstance(s, str) for s in (title, body, action)) or not title or not body
                or event.get("kind") not in ("通知", "进展", "待确认", "资料", "讨论")):
            continue
        ids = event.get("message_ids")
        if not isinstance(ids, list) or any(
            not any(mid in ids for mid in facts[i-1]["source_ids"]) for i in indexes
        ):
            continue
        add("事件简报", f"{title}：{body}" + ("\n" + action if action else ""), ids)
        items[-1]["event"] = {key: event.get(key, "") for key in ("title", "body", "action", "kind")}
        items[-1]["event"]["facts"] = indexes
        items[-1]["event"]["links"] = event.get("links", [])
        if event.get("priority") in ("重点", "普通", "补充"):
            items[-1]["event"]["priority"] = event["priority"]
        if payload.get("brief_version") == 2 and isinstance(event.get("background_ids"), list):
            items[-1]["event"]["background_ids"] = [
                mid for mid in event["background_ids"] if isinstance(mid, str) and mid
            ][:12]
        used.update(indexes)
    return items


def load_verified_report_sources(
    connection: sqlite3.Connection, json_path: str | Path, *, group_id: int,
    start_date: str, end_date: str, timezone_name: str, include_speakers: bool = False,
) -> list[dict[str, object]] | None:
    """Discard references that are missing, from another group, or outside the report."""
    try:
        payload = json_path if isinstance(json_path, dict) else json.loads(Path(json_path).read_text(encoding="utf-8"))
        items = extract_report_sources(payload) if isinstance(payload, dict) else None
    except (OSError, ValueError, TypeError):
        return None
    if items is None:
        return None
    ids = list(dict.fromkeys(
        source_id for item in items for source_id in item["source_ids"]
    ))
    prior_ids = {mid for item in items for mid in item.get("event", {}).get("background_ids", [])}
    if include_speakers:
        ids.extend(prior_ids.difference(ids))
        for item in items:
            item["source_speakers"] = {}
    if not ids:
        return items
    rows = []
    need_links = include_speakers and any(
        "http" in item["text"] or item.get("event", {}).get("links") for item in items
    )
    columns = "msg_id, timestamp, sender_qq, content_json" if include_speakers else "msg_id, timestamp"
    if need_links or (include_speakers and prior_ids):
        columns += ", text"
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        placeholders = ",".join("?" for _ in batch)
        rows.extend(connection.execute(
            f"SELECT {columns} FROM messages WHERE group_id=? AND msg_id IN ({placeholders})",
            (group_id, *batch),
        ).fetchall())
    local_timezone = ZoneInfo(timezone_name)
    valid_ids: set[str] = set()
    names = {}
    destinations = {}
    previous = {}
    earliest = date.fromordinal(max(1, date.fromisoformat(start_date).toordinal() - 3)).isoformat() if prior_ids else start_date
    for row in rows:
        try:
            timestamp = datetime.fromisoformat(row["timestamp"])
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            local_date = timestamp.astimezone(local_timezone).date().isoformat()
        except (TypeError, ValueError):
            continue
        if (include_speakers and row["msg_id"] in prior_ids and earliest <= local_date < start_date
                and row["text"] and len(row["text"]) <= 1500):
            previous[row["msg_id"]] = {
                "time": timestamp.astimezone(local_timezone).strftime("%m月%d日 %H:%M"),
                "sender": sender_fields(row).get("sender_name") or "群成员", "text": row["text"],
            }
        if start_date <= local_date <= end_date:
            valid_ids.add(row["msg_id"])
            if include_speakers and (name := sender_fields(row).get("sender_name")):
                names[row["msg_id"]] = name
            if need_links:
                destinations[row["msg_id"]] = set(source_urls(row["text"] or ""))
    for item in items:
        if item.get("event") and (not valid_ids.issuperset(item["source_ids"]) or
                (include_speakers and any(mid not in previous for mid in item["event"].get("background_ids", [])))):
            # Missing even one correction can reverse the meaning of a combined event.
            item["source_ids"] = []
        item["source_ids"] = [source_id for source_id in item["source_ids"] if source_id in valid_ids]
        item["status"] = "cited" if item["source_ids"] else "unverified"
        if include_speakers:
            speakers = {msg_id: names[msg_id] for msg_id in item["source_ids"] if msg_id in names}
            item["source_speakers"] = speakers
            item["display_text"] = quote_report_speakers(item["text"], speakers.values())
            if event := item.get("event"):
                event["background"] = [previous[mid] for mid in event.pop("background_ids", [])
                                       if mid in previous]
                for field in ("title", "body", "action"):
                    event[field] = quote_report_speakers(event[field], speakers.values())
                links = event.pop("links")
                item["links"] = [
                    {"url": link["url"], "label": link["label"]}
                    for link in (links if isinstance(links, list) else [])
                    if isinstance(link, dict) and isinstance(link.get("label"), str)
                    and isinstance(link.get("url"), str) and link.get("message_id") in item["source_ids"]
                    and link["url"] in destinations[link["message_id"]]
                ]
            elif "http" in item["text"]:
                item["links"] = [
                    {"url": url, "label": urlsplit(url).hostname}
                    for url in dict.fromkeys(source_urls(item["text"]))
                    if any(url in destinations[mid] for mid in item["source_ids"])
                ]
    return items
