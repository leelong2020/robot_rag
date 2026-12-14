"""索引状态与重建接口。"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse

from ..deps import get_index_task, get_rag
from ..services.indexer import IndexTask

router = APIRouter(prefix="/api/index", tags=["index"])


@router.get("/status")
def status(index_task: IndexTask = Depends(get_index_task)) -> dict:
    return index_task.snapshot()


@router.post("/rebuild")
def rebuild(
    payload: Optional[Dict[str, Any]] = Body(default=None),
    rag: Any = Depends(get_rag),
    index_task: IndexTask = Depends(get_index_task),
):
    full = bool((payload or {}).get("full"))
    started = index_task.start(rag, full=full)
    snapshot = index_task.snapshot()
    if not started:
        snapshot["error"] = "已有索引重建任务在进行中。"
        return JSONResponse(status_code=409, content=snapshot)
    return JSONResponse(status_code=202, content=snapshot)
