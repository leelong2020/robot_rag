"""导入任务查询、批次进度与 SSE 事件。"""

from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from .. import errors
from ..deps import get_ingestion_worker
from ..services import ingestion
from ..services.ingestion import TERMINAL_STATUSES, IngestionWorker

try:
    from ....src import ingest as ingest_module
except ImportError:  # pragma: no cover - 包内导入
    from src import ingest as ingest_module  # type: ignore

router = APIRouter(prefix="/api/ingestion", tags=["ingestion"])


def _require_task(task_id: str) -> dict:
    task = ingest_module.get_task(task_id)
    if task is None:
        raise errors.ApiError(404, "导入任务不存在。", code="not_found")
    return ingestion.task_payload(task)


@router.get("/tasks/{task_id}")
def get_task(task_id: str) -> dict:
    return _require_task(task_id)


@router.get("/tasks")
def list_tasks(
    batch_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=1000),
) -> dict:
    tasks = ingest_module.list_tasks(
        batch_id=batch_id, status=status, limit=limit
    )
    return {
        "total": len(tasks),
        "tasks": [ingestion.task_payload(task) for task in tasks],
    }


@router.get("/batches/{batch_id}")
def get_batch(batch_id: str) -> dict:
    summary = ingest_module.batch_statistics(batch_id)
    summary["tasks"] = [
        ingestion.task_payload(task) for task in summary.get("tasks") or []
    ]
    return summary


@router.post("/tasks/{task_id}/retry")
def retry_task(
    task_id: str,
    worker: IngestionWorker = Depends(get_ingestion_worker),
) -> dict:
    task = ingest_module.get_task(task_id)
    if task is None:
        raise errors.ApiError(404, "导入任务不存在。", code="not_found")
    if task.get("status") not in {"failed", "cancelled"}:
        raise errors.ApiError(
            409, "只有失败或已取消的任务可以重试。", code="conflict"
        )
    updated = ingest_module.requeue_task(
        task_id, error_message="", increment_retry=False
    )
    worker.start()
    return ingestion.task_payload(updated or task)


@router.get("/tasks/{task_id}/events")
async def task_events(task_id: str) -> StreamingResponse:
    _require_task(task_id)

    async def stream() -> AsyncIterator[str]:
        last = ""
        while True:
            task = ingest_module.get_task(task_id)
            if task is None:
                yield "event: error\ndata: {\"error\": \"任务不存在\"}\n\n"
                return
            payload = ingestion.task_payload(task)
            body = json.dumps(payload, ensure_ascii=False)
            if body != last:
                last = body
                yield f"event: progress\ndata: {body}\n\n"
            if payload["status"] in TERMINAL_STATUSES:
                return
            await asyncio.sleep(0.5)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
