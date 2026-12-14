"""FastAPI 依赖。"""

from __future__ import annotations

from typing import Any

from fastapi import Request

from .services.indexer import IndexTask
from .services.ingestion import IngestionWorker


def get_rag(request: Request) -> Any:
    return request.app.state.rag


def get_index_task(request: Request) -> IndexTask:
    return request.app.state.index_task


def get_ingestion_worker(request: Request) -> IngestionWorker:
    return request.app.state.ingestion_worker
