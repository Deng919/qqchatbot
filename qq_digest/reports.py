from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4


_REPLACE_RETRY_WINERRORS = frozenset({5, 32, 33})


def _replace_with_retry(source: Path, target: Path) -> None:
    """Replace one report file, tolerating a short Windows file lock."""
    for attempt in range(3):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in _REPLACE_RETRY_WINERRORS:
                raise
            if attempt == 2:
                raise
            time.sleep(0.1 * (attempt + 1))


@dataclass(frozen=True)
class ReportPaths:
    markdown: Path
    json: Path


@dataclass
class PreparedReportWrite:
    paths: ReportPaths
    temporary_paths: dict[Path, Path]
    backup_paths: dict[Path, Path] = field(default_factory=dict)
    installed_paths: list[Path] = field(default_factory=list)
    closed: bool = False

    def install(self) -> None:
        if self.closed:
            raise RuntimeError("报告写入事务已经结束")
        try:
            for target in self.temporary_paths:
                if target.exists():
                    backup = target.with_name(f".{target.name}.{uuid4().hex}.bak")
                    shutil.copy2(target, backup)
                    self.backup_paths[target] = backup
            for target, temporary in self.temporary_paths.items():
                _replace_with_retry(temporary, target)
                self.installed_paths.append(target)
        except Exception:
            self.rollback()
            raise

    def rollback(self) -> None:
        if self.closed:
            return
        while self.installed_paths:
            target = self.installed_paths[-1]
            backup = self.backup_paths.get(target)
            if backup is not None and backup.exists():
                _replace_with_retry(backup, target)
            else:
                target.unlink(missing_ok=True)
            # A later restore can encounter a Windows file lock. Do not retry
            # a successfully restored file after its backup has been consumed.
            self.installed_paths.pop()
            self.backup_paths.pop(target, None)
        self._cleanup()

    def finalize(self) -> None:
        if self.closed:
            return
        self._cleanup()

    def _cleanup(self) -> None:
        for temporary in self.temporary_paths.values():
            temporary.unlink(missing_ok=True)
        for backup in self.backup_paths.values():
            backup.unlink(missing_ok=True)
        self.closed = True


def render_markdown(
    *,
    group_name: str,
    report_date: str,
    window: str,
    topics: list[str | Mapping[str, object]],
    conclusions: list[str | Mapping[str, object]],
    resources: list[str | Mapping[str, object]],
    tasks: list[str | Mapping[str, object]],
    open_questions: list[str | Mapping[str, object]],
    deterministic: dict[str, list[str]],
    quality_note: str,
    overview: str = "",
    overview_source_ids: list[str] | None = None,
    title_suffix: str = "日报",
    date_label: str = "日期",
    announcements: Sequence[Mapping[str, object]] = (),
    generation_note: str = "",
    events: Sequence[Mapping[str, object]] = (),
) -> str:
    def bullets(items: list[str]) -> list[str]:
        return [f"- {item}" for item in items if item.strip()]

    def cite_line(text: str, source_ids: object) -> str:
        if not isinstance(source_ids, list):
            return text
        ids = [value for value in source_ids if isinstance(value, str) and value]
        return f"{text} 〔原消息：{'、'.join(ids)}〕" if ids else f"待核实：{text}"

    def topic_line(item: str | Mapping[str, object]) -> str:
        if isinstance(item, str):
            return item
        title = str(item.get("topic", "")).strip()
        summary = str(item.get("summary", "")).strip()
        line = f"**{title}**：{summary}" if summary else title
        return cite_line(line, item.get("message_ids"))

    def resource_line(item: str | Mapping[str, object]) -> str:
        if isinstance(item, str):
            return item
        title = str(item.get("title", "")).strip()
        url = str(item.get("url", "")).strip()
        description = str(item.get("description", "")).strip()
        label = f"[{title}]({url})" if url else title
        line = f"{label}：{description}" if description else label
        return cite_line(line, item.get("message_ids"))

    def statement_line(item: str | Mapping[str, object]) -> str:
        if isinstance(item, str):
            return item
        return cite_line(str(item.get("text", "")).strip(), item.get("message_ids"))

    lines = [
        f"# {group_name}{title_suffix}",
        "",
        f"- {date_label}：{report_date}",
        f"- 时间窗：{window}",
    ]
    repeated_overview = (
        len(topics) == 1
        and overview.strip() in topic_line(topics[0])
    )
    if overview.strip() and not repeated_overview and not events:
        lines.extend(["", "## 今日概览", cite_line(overview.strip(), overview_source_ids)])
    if generation_note:
        lines.extend(["", generation_note])

    if events:
        lines.extend(["", "## 事件简报"])
        for event in events:
            content = f"**{event['title']}**：{event['body']}"
            if event.get("action"):
                content += " " + str(event["action"])
            lines.append("- " + cite_line(" ".join(content.splitlines()), event["message_ids"]))
        lines.extend(["", "## 分项记录"])

    for title, items in (
        ("通知与截止时间", [statement_line(item) for item in announcements]),
        ("主要话题", [topic_line(item) for item in topics]),
        ("重要结论", [statement_line(item) for item in conclusions]),
        ("资源与链接", [resource_line(item) for item in resources]),
        ("任务或承诺", [statement_line(item) for item in tasks]),
        ("未解决问题或争议", [statement_line(item) for item in open_questions]),
    ):
        content = bullets(items)
        if content:
            lines.extend(["", f"## {title}", *content])
    if quality_note.strip():
        lines.extend(["", "## 数据范围", quality_note.strip()])
    return "\n".join(lines) + "\n"


class ReportWriter:
    def __init__(self, output_dir: Path):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def write(
        self,
        *,
        group_id: int,
        group_name: str,
        report_date: str,
        markdown: str,
        payload: dict,
    ) -> ReportPaths:
        prepared = self.prepare_named(
            f"{report_date}__{group_id}", markdown, payload
        )
        try:
            prepared.install()
            prepared.finalize()
        except Exception:
            prepared.rollback()
            raise
        return prepared.paths

    def prepare_named(
        self, stem: str, markdown: str, payload: dict
    ) -> PreparedReportWrite:
        if not stem or Path(stem).name != stem or stem in {".", ".."}:
            raise ValueError("报告文件名无效")
        markdown_path = self.output_dir / f"{stem}.md"
        json_path = self.output_dir / f"{stem}.json"
        contents = {
            markdown_path: markdown,
            json_path: json.dumps(payload, ensure_ascii=False, indent=2),
        }
        temporary_paths: dict[Path, Path] = {}
        try:
            for target, content in contents.items():
                temporary_paths[target] = self._prepare_text(target, content)
        except Exception:
            for temporary in temporary_paths.values():
                temporary.unlink(missing_ok=True)
            raise
        return PreparedReportWrite(
            paths=ReportPaths(markdown=markdown_path, json=json_path),
            temporary_paths=temporary_paths,
        )

    @staticmethod
    def _prepare_text(target: Path, content: str) -> Path:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
            return Path(handle.name)


def published_report_is_valid(markdown_path: str | Path, json_path: str | Path) -> bool:
    """Return true only for a readable Markdown/JSON report pair."""
    try:
        Path(markdown_path).read_text(encoding="utf-8")
        payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    return isinstance(payload, dict)
