"""知识库文档接口。"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, Query

from ..deps import get_index_task, get_rag
from ..errors import ApiError
from ..services import documents
from ..services.indexer import IndexTask

router = APIRouter(prefix="/api", tags=["documents"])


def _request_reindex(rag: Any, index_task: IndexTask) -> Dict[str, Any]:
    if not getattr(rag, "IMPORT_AUTO_REINDEX", True):
        return {
            "state": "idle",
            "message": "已保存修改，请手动点击“重建索引”",
        }
    return index_task.request(rag)


@router.get("/documents")
def list_documents(rag: Any = Depends(get_rag)) -> dict:
    return documents.serialize_catalog(documents.document_catalog(rag))


@router.get("/document")
def get_document(
    source: str = Query(default=""),
    rag: Any = Depends(get_rag),
) -> dict:
    if not source:
        raise ApiError(400, "缺少 source 参数。", code="invalid_request")
    return documents.document_detail(rag, source)


@router.put("/document")
def update_document(
    payload: Dict[str, Any] = Body(...),
    rag: Any = Depends(get_rag),
    index_task: IndexTask = Depends(get_index_task),
) -> dict:
    document = documents.update_document(
        rag, payload.get("source"), payload.get("content")
    )
    document["reindex"] = _request_reindex(rag, index_task)
    return document


@router.delete("/document")
def delete_document(
    source: str = Query(default=""),
    rag: Any = Depends(get_rag),
    index_task: IndexTask = Depends(get_index_task),
) -> dict:
    result = documents.delete_document(rag, source)
    result["reindex"] = _request_reindex(rag, index_task)
    return result
