"""Authenticated, bounded summary input preview; never calls collection or AI."""
from datetime import date
import asyncio
from .worker_threads import guarded_to_thread
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool

from ..manual_summary import ManualSummaryRequest
from ..summary_generation import preview_summary, validate_summary_groups
from ..summary_progress import SummaryProgress, ProgressExists
from ..operations import OperationBlocked, OperationBusy


_BUSY_REASONS = {
    'daily': '自动日报正在运行',
    'manual_summary': '已有手动摘要正在生成',
    'sync': '正在同步群消息',
    'refresh': '正在刷新消息数据库',
    'collect': '正在采集群消息',
    'history_inspection': '正在检查历史记录',
    'backup': '正在备份归档',
    'external': '另一个 QQ Digest 实例或后台任务正在使用同一份归档',
}


class PreviewPayload(BaseModel):
    group_ids: list[Annotated[int, Field(strict=True, ge=-(2**63), le=2**63-1)]] = Field(min_length=1, max_length=100)
    start_date: date
    end_date: date


class GenerationPayload(PreviewPayload):
    generation_id: UUID | None = None
    include_background: StrictBool = False


def add_summary_generation_routes(app, *, archive, config, require_login, run_summary, operations):
    progress = SummaryProgress()
    workers = set()

    def worker_done(task):
        workers.discard(task)
        if not task.cancelled():
            task.exception()  # Consume failures even if the requesting page disconnected.

    @app.get('/api/summaries/progress', dependencies=[Depends(require_login)])
    async def generation_progress(generation_id: UUID | None = None):
        snapshot = progress.snapshot(str(generation_id) if generation_id else None)
        if generation_id and snapshot is None:
            raise HTTPException(404, detail='本次进度已不存在，程序可能已重启；请检查已有摘要和运行记录')
        return {'generation': snapshot}

    @app.post('/api/reports/range/preview', dependencies=[Depends(require_login)])
    async def preview(payload: PreviewPayload):
        try:
            request = ManualSummaryRequest(payload.group_ids, payload.start_date, payload.end_date)
            return preview_summary(archive, request, config.summary.timezone if config else 'Asia/Shanghai')
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post('/api/summaries', dependencies=[Depends(require_login)])
    async def generate(payload: GenerationPayload):
        if config is None:
            raise HTTPException(400,detail='未加载配置，无法生成摘要')
        try:
            ManualSummaryRequest(payload.group_ids, payload.start_date, payload.end_date)
        except ValueError as exc:
            raise HTTPException(422, detail=str(exc)) from exc

        claim = operations.claim('manual_summary', hold_storage=False)
        try:
            claim.__enter__()
        except OperationBlocked as exc:
            raise HTTPException(409, detail=str(exc)) from exc
        except OperationBusy as exc:
            reasons = [_BUSY_REASONS.get(kind, '归档维护任务正在运行') for kind in exc.active]
            raise HTTPException(409, detail={
                'code': 'summary_busy', 'message': '、'.join(dict.fromkeys(reasons)),
                'active': exc.active,
            }) from exc

        identifier = str(payload.generation_id or uuid4())
        try:
            # A stale selection after a group change is a rejected form, not a failed AI run.
            try:
                validate_summary_groups(archive, payload.group_ids)
            except ValueError as exc:
                raise HTTPException(422, detail=str(exc)) from exc
            progress.start(identifier, payload.model_dump(mode='json', exclude={'generation_id'}, exclude_defaults=True))
        except BaseException as exc:
            claim.__exit__(None, None, None)
            if isinstance(exc, ProgressExists):
                raise HTTPException(409, detail={'code': 'summary_exists', 'message': str(exc)}) from exc
            raise

        async def worker():
            try:
                result = await guarded_to_thread(
                    run_summary, config, payload, single_day_as_daily=True,
                    on_progress=lambda **event: progress.update(identifier, **event),
                )
                progress.finish(identifier, result=result)
                return result
            except ValueError as exc:
                progress.finish(identifier, error=str(exc))
                raise HTTPException(422, detail={'code': 'summary_failed', 'message': str(exc)}) from exc
            except Exception:
                progress.finish(identifier, error='任务处理失败，请查看运行记录。已生成的摘要可以继续阅读。')
                raise
            finally:
                # The worker owns the task claim, independent of request cancellations.
                claim.__exit__(None, None, None)

        task = asyncio.create_task(worker())
        workers.add(task)
        task.add_done_callback(worker_done)
        return await asyncio.shield(task)
