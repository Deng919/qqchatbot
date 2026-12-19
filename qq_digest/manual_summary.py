from __future__ import annotations

import json
import logging
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Sequence
from zoneinfo import ZoneInfo

from .archive import Archive
from .candidates import CandidateService
from .group_summary import GroupSummaryBuilder, summary_input_fingerprint
from .report_revisions import ReportRevisionService, RevisionConflict
from .reports import ReportWriter, published_report_is_valid
from .summary import Summarizer


logger = logging.getLogger(__name__)
@dataclass(frozen=True)
class ManualSummaryRequest:
    group_ids: Sequence[int]
    start_date: date
    end_date: date
    include_background: bool = False

    def __post_init__(self) -> None:
        group_ids = tuple(self.group_ids)
        object.__setattr__(self, "group_ids", group_ids)
        if not group_ids:
            raise ValueError("至少选择一个群")
        if len(set(group_ids)) != len(group_ids):
            raise ValueError("群列表中存在重复项")
        if self.start_date > self.end_date:
            raise ValueError("开始日期不得晚于结束日期")
        if (self.end_date - self.start_date).days + 1 > 7:
            raise ValueError("最多选择 7 个自然日")


@dataclass(frozen=True)
class ManualReportResult:
    report_id: int
    report_key: str
    group_id: int
    group_name: str
    start_date: str
    end_date: str


@dataclass(frozen=True)
class ManualGroupFailure:
    group_id: int
    group_name: str
    stage: str
    error: str


@dataclass
class ManualSummaryResult:
    created_reports: list[ManualReportResult] = field(default_factory=list)
    reused_reports: list[ManualReportResult] = field(default_factory=list)
    skipped_groups: list[dict[str, object]] = field(default_factory=list)
    failed_groups: list[ManualGroupFailure] = field(default_factory=list)

    @property
    def status(self) -> str:
        return "partial_success" if self.failed_groups else "success"


def range_window(
    request: ManualSummaryRequest, timezone: ZoneInfo
) -> tuple[datetime, datetime]:
    start = datetime.combine(request.start_date, time.min, tzinfo=timezone)
    end = datetime.combine(
        request.end_date + timedelta(days=1), time.min, tzinfo=timezone
    )
    return start, end


class ManualSummaryService:
    def __init__(
        self,
        *,
        archive: Archive,
        ai_client,
        report_dir: Path,
        max_context_chars: int,
        timezone_name: str,
        knowledge_paths: dict[str, Path] | None = None,
        single_day_as_daily: bool = False,
        attachment_config=None,
        archive_phase=nullcontext,
    ) -> None:
        self.archive = archive
        self.archive_phase = archive_phase
        from .attachments import AttachmentService
        self.attachments = AttachmentService(archive, attachment_config, write_phase=archive_phase)
        self.candidates = CandidateService(archive)
        self.report_writer = ReportWriter(report_dir)
        self.max_context_chars = max_context_chars
        self.summarizer = Summarizer(
            ai=ai_client,
            max_context_chars=max_context_chars,
        )
        self.timezone = ZoneInfo(timezone_name)
        self.knowledge_paths = knowledge_paths or {}
        self.single_day_as_daily = single_day_as_daily

    def run(self, request: ManualSummaryRequest, *, on_progress=None) -> ManualSummaryResult:
        with self.archive_phase():
            job_id = self.archive.start_job("manual_summary")
        try:
            result = self._run_groups(request, on_progress=on_progress)
        except Exception as exc:
            with self.archive_phase():
                self.archive.finish_job(job_id, "failed", self._safe_error(exc))
            raise
        failures = json.dumps([asdict(item) for item in result.failed_groups], ensure_ascii=False)
        with self.archive_phase():
            self.archive.finish_job(job_id, result.status, failures if result.failed_groups else "")
        return result

    @staticmethod
    def _selected_groups(archive: Archive, group_ids: Sequence[int]):
        enabled = {group.group_id: group for group in archive.summary_groups(enabled_only=True)}
        missing = [group_id for group_id in group_ids if group_id not in enabled]
        if missing:
            joined = "、".join(str(group_id) for group_id in missing)
            raise ValueError(f"群 {joined} 不存在或未启用，或已注册为二手群，不能生成普通摘要")
        return [enabled[group_id] for group_id in group_ids]

    def _run_groups(self, request, *, on_progress=None) -> ManualSummaryResult:
        start, end = range_window(request, self.timezone)
        start_date = request.start_date.isoformat()
        end_date = request.end_date.isoformat()
        kind = 'daily' if self.single_day_as_daily and start_date == end_date else 'range'
        report_date = start_date if kind == 'daily' else f"{start_date} 至 {end_date}"
        result = ManualSummaryResult()
        builder = GroupSummaryBuilder(self.summarizer)
        id_field = 'report_id' if kind == 'daily' else 'manual_report_id'

        def report_for(archive, group_id):
            if kind == 'daily':
                return archive.report_for(group_id, start_date)
            return archive.manual_report_for(group_id, start_date, end_date, 'adaptive')

        snapshots = []
        with self.archive_phase(), self.archive.read_snapshot() as reader:
            groups = self._selected_groups(reader, request.group_ids)
            knowledge_base = self._load_knowledge_base()
            revisions = ReportRevisionService(reader)
            for group in groups:
                messages = reader.messages_in_window(group.group_id, start, end)
                background = (
                    reader.messages_in_window(group.group_id, start - timedelta(days=3), start)
                    if request.include_background else []
                )
                existing = report_for(reader, group.group_id)
                version = revisions.current_version(kind, existing[id_field]) if existing is not None else None
                snapshots.append((group, messages, background, existing, version))

        def progress(group, stage):
            if on_progress is not None:
                try:
                    on_progress(
                        group_id=group.group_id,
                        group_name=group.name,
                        stage=stage,
                    )
                except Exception as exc:
                    # Progress is an observability hook. A broken UI/reporting
                    # sink must never turn a successfully generated report into
                    # a failed job.
                    logger.warning("手动摘要进度回调失败: %s", exc)

        for group, messages, background, existing, version in snapshots:
            progress(group, 'scanning')
            messages = self.attachments.prepare(messages)
            if not messages:
                result.skipped_groups.append(
                    {
                        "group_id": group.group_id,
                        "group_name": group.name,
                        "reason": "所选范围没有归档消息",
                    }
                )
                progress(group, 'skipped')
                continue
            fingerprint = summary_input_fingerprint(
                group=group,
                report_kind=kind,
                messages=messages,
                timezone=self.timezone,
                knowledge_base=knowledge_base,
                max_context_chars=self.max_context_chars,
                background_messages=background,
            )
            if (
                existing is not None
                and existing["input_fingerprint"] == fingerprint
                and published_report_is_valid(
                    existing["markdown_path"], existing["json_path"]
                )
                and (kind != 'daily' or self._compatible_day(existing,start,end))
            ):
                result.reused_reports.append(self._report_result(existing, group, kind))
                progress(group, 'reused')
                continue

            stage = "summary"
            try:
                progress(group, 'summary')
                artifact = builder.build(
                    group=group,
                    window_start=start,
                    window_end=end,
                    report_date=report_date,
                    candidate_date=end_date,
                    messages=messages,
                    timezone=self.timezone,
                    knowledge_base=knowledge_base,
                    report_kind=kind,
                    background_messages=background,
                )
                stage = "publication"
                progress(group, 'publication')
                stem = (
                    f"range__{start_date}__{end_date}__"
                    f"{group.group_id}__adaptive"
                )
                if kind == 'daily':
                    stem = f'{start_date}__{group.group_id}'
                payload = {
                    **artifact.payload,
                    "report_kind": kind,
                    "start_date": start_date,
                    "end_date": end_date,
                    "window_end_inclusive": False,
                }
                with self.archive_phase():
                    prepared = self.report_writer.prepare_named(stem, artifact.markdown, payload)
                    try:
                        with self.archive.transaction():
                            self.archive.connection.execute('BEGIN IMMEDIATE')
                            if self._selected_groups(self.archive, [group.group_id])[0] != group:
                                raise RevisionConflict('群设置已变化，请重新生成摘要')
                            current = report_for(self.archive, group.group_id)
                            if current != existing or (
                                current is not None
                                and ReportRevisionService(self.archive).current_version(kind, current[id_field]) != version
                            ):
                                raise RevisionConflict('报告已有变化，请核对后重新生成')
                            old_candidate_ids = (
                                self.archive.candidates_for_report(current["candidate_ids"])
                                if current is not None else []
                            )
                            candidate_ids = [
                                self.candidates.create_in_transaction(**kwargs)
                                for kwargs in artifact.candidate_kwargs
                            ]
                            record = self.archive.record_report_in_transaction if kind == 'daily' else self.archive.record_manual_report_in_transaction
                            scope = {'report_date': start_date} if kind == 'daily' else dict(start_date=start_date, end_date=end_date, detail_mode='adaptive')
                            record(
                                group_id=group.group_id,
                                **scope,
                                effective_template="adaptive",
                                markdown_path=prepared.paths.markdown,
                                json_path=prepared.paths.json,
                                candidate_ids=candidate_ids,
                                input_fingerprint=fingerprint,
                                source_message_count=artifact.source_message_count,
                                revision_markdown=artifact.markdown,
                                revision_payload=payload,
                            )
                            self.archive.delete_unreferenced_pending_candidates_in_transaction(old_candidate_ids)
                            prepared.install()
                    except Exception:
                        prepared.rollback()
                        raise
                    prepared.finalize()
                    row = report_for(self.archive, group.group_id)
                if row is None:
                    raise RuntimeError("范围报告记录不存在")
                result.created_reports.append(self._report_result(row, group, kind))
                progress(group, 'created')
            except Exception as exc:
                logger.error(
                    "群 %s 手动范围总结失败: %s",
                    group.name,
                    exc,
                    exc_info=True,
                )
                result.failed_groups.append(
                    ManualGroupFailure(
                        group_id=group.group_id,
                        group_name=group.name,
                        stage=stage,
                        error=self._safe_error(exc),
                    )
                )
                progress(group, 'failed')
        return result

    def _load_knowledge_base(self) -> str:
        parts: list[str] = []
        for path in self.knowledge_paths.values():
            if path.exists():
                content = path.read_text(encoding="utf-8")
                if content.strip():
                    parts.append(content)
        return "\n\n".join(parts)

    @staticmethod
    def _safe_error(exc: Exception) -> str:
        detail = " ".join(str(exc).split())[:200]
        return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__

    @staticmethod
    def _report_result(row, group, kind='range') -> ManualReportResult:
        report_id = int(row['report_id'] if kind == 'daily' else row["manual_report_id"])
        return ManualReportResult(
            report_id=report_id,
            report_key=f"{kind}:{report_id}",
            group_id=group.group_id,
            group_name=group.name,
            start_date=row['report_date'] if kind == 'daily' else row["start_date"],
            end_date=row['report_date'] if kind == 'daily' else row["end_date"],
        )

    @staticmethod
    def _compatible_day(row, start, end) -> bool:
        """Same inputs may reuse a natural day's earlier cutoff; never an unknown window."""
        try:
            payload=json.loads(Path(row['json_path']).read_text(encoding='utf-8'))
            lower=datetime.fromisoformat(payload['window_start'])
            upper=datetime.fromisoformat(payload['window_end'])
            return lower.tzinfo is not None and upper.tzinfo is not None and lower==start and start<upper<=end
        except (OSError,UnicodeError,ValueError,TypeError,KeyError):
            return False
