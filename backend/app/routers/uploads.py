"""分片断点续传接口。

前端对大文件先调用 ``/api/uploads/init``，再按 8MB 左右的分片 PUT，
最后 ``/complete`` 合并。分片编号从 0 开始，重复 PUT 同一编号是幂等的。
"""

from __future__ import annotations

import uuid
from typing import Any, Dict

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from .. import errors
from ..deps import get_ingestion_worker
from ..services import imports
from ..services.ingestion import IngestionWorker

try:
    from ....src import importers as importers_module
    from ....src import ingest as ingest_module
except ImportError:  # pragma: no cover - 包内导入
    from src import importers as importers_module  # type: ignore
    from src import ingest as ingest_module  # type: ignore

router = APIRouter(prefix="/api", tags=["uploads"])

MAX_PART_BYTES = ingest_module.MAX_CHUNK_SIZE


def _storage_error(exc: ingest_module.IngestStorageError) -> errors.ApiError:
    status = 400
    if exc.code == "upload_not_found":
        status = 404
    elif exc.code == "too_large":
        status = 413
    elif exc.code == "upload_closed":
        status = 409
    return errors.ApiError(status, str(exc), code=exc.code)


def _session_payload(session: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "upload_id": session.get("id"),
        "filename": session.get("filename"),
        "relative_path": session.get("relative_path") or "",
        "total_size": int(session.get("total_size") or 0),
        "chunk_size": int(session.get("chunk_size") or 0),
        "total_chunks": int(session.get("total_chunks") or 0),
        "status": session.get("status"),
        "expires_at": session.get("expires_at"),
    }


@router.post("/uploads/init")
def init_upload(payload: Dict[str, Any]) -> dict:
    filename = str(payload.get("filename") or "").strip()
    if not filename:
        raise errors.ApiError(400, "缺少 filename。", code="invalid_request")
    try:
        original = importers_module.validate_filename(filename)
        total_size = int(payload.get("size") or 0)
        chunk_size = int(
            payload.get("chunk_size") or ingest_module.DEFAULT_CHUNK_SIZE
        )
    except (TypeError, ValueError) as exc:
        raise errors.ApiError(
            400, f"上传参数不合法：{exc}", code="invalid_request"
        ) from exc

    suffix = original.lower()
    limit = (
        imports.max_pdf_bytes()
        if suffix.endswith(".pdf")
        else imports.max_file_bytes()
    )
    if total_size > limit:
        raise errors.ApiError(
            413,
            f"{original} 超过 {limit // (1024 * 1024) or 1} MB 限制。",
            code="too_large",
        )

    ingest_module.cleanup_expired_uploads()
    try:
        session = ingest_module.create_upload_session(
            original,
            total_size,
            relative_path=str(payload.get("relative_path") or ""),
            chunk_size=chunk_size,
            max_bytes=limit,
        )
    except ingest_module.IngestStorageError as exc:
        raise _storage_error(exc) from exc
    return _session_payload(session)


@router.put("/uploads/{upload_id}/parts/{part_number}")
async def put_part(
    upload_id: str, part_number: int, request: Request
) -> dict:
    length = request.headers.get("content-length")
    if length:
        try:
            if int(length) > MAX_PART_BYTES:
                raise errors.ApiError(
                    413,
                    f"单个分片不能超过 {MAX_PART_BYTES // (1024 * 1024)} MB。",
                    code="too_large",
                )
        except ValueError as exc:
            raise errors.ApiError(
                400, "Content-Length 不合法。", code="invalid_request"
            ) from exc

    body = await request.body()
    try:
        return await run_in_threadpool(
            ingest_module.save_upload_part,
            upload_id,
            part_number,
            [body],
        )
    except ingest_module.IngestStorageError as exc:
        raise _storage_error(exc) from exc


@router.get("/uploads/{upload_id}")
def upload_status(upload_id: str) -> dict:
    try:
        return ingest_module.upload_progress(upload_id)
    except ingest_module.IngestStorageError as exc:
        raise _storage_error(exc) from exc


@router.post("/uploads/{upload_id}/complete")
def complete_upload(upload_id: str) -> dict:
    try:
        staged = ingest_module.complete_upload_session(upload_id)
    except ingest_module.IngestStorageError as exc:
        raise _storage_error(exc) from exc
    return {
        "upload_id": upload_id,
        "document_id": staged.document_id,
        "filename": staged.filename,
        "size": staged.size,
        "sha256": staged.digest,
        "status": "uploaded",
    }


@router.delete("/uploads/{upload_id}")
def cancel_upload(upload_id: str) -> dict:
    ingest_module.cancel_upload_session(upload_id)
    return {"upload_id": upload_id, "status": "cancelled"}


@router.post("/import/from-upload")
def import_from_upload(
    payload: Dict[str, Any],
    worker: IngestionWorker = Depends(get_ingestion_worker),
) -> dict:
    upload_id = str(payload.get("upload_id") or "").strip()
    if not upload_id:
        raise errors.ApiError(400, "缺少 upload_id。", code="invalid_request")
    session = ingest_module.get_upload_session(upload_id)
    if session is None:
        raise errors.ApiError(404, "上传会话不存在。", code="upload_not_found")
    try:
        staged = ingest_module.complete_upload_session(upload_id)
    except ingest_module.IngestStorageError as exc:
        raise _storage_error(exc) from exc

    fields = {
        "status": payload.get("status") or "",
        "tags": payload.get("tags") or "",
        "category": payload.get("category") or "",
        "ocr_mode": payload.get("ocr_mode") or "",
        "ocr_pages": payload.get("ocr_pages") or "",
        "auto_reindex": (
            "true" if payload.get("auto_reindex", True) else "false"
        ),
        "relative_path": payload.get("relative_path")
        or session.get("relative_path")
        or "",
    }
    batch_id = str(payload.get("batch_id") or "").strip() or (
        f"batch_{uuid.uuid4().hex}"
    )
    result = imports.submit_staged(
        [(0, staged)], fields, worker=worker, batch_id=batch_id
    )
    result["batch_id"] = batch_id
    result["reindex"] = (
        {"state": "queued", "message": "导入任务完成后自动重建索引"}
        if result.get("tasks")
        else {"state": "idle", "message": "未创建导入任务"}
    )
    return result
