"""文档导入、预览、异步任务与自动分类接口。"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, UploadFile
from starlette.concurrency import run_in_threadpool

from .. import errors
from ..deps import get_index_task, get_ingestion_worker, get_rag
from ..services import imports, uploads
from ..services.indexer import IndexTask
from ..services.ingestion import IngestionWorker

try:
    from ....src import importers as importers_module
    from ....src import ingest as ingest_module
except ImportError:  # pragma: no cover - 包内导入
    from src import importers as importers_module  # type: ignore
    from src import ingest as ingest_module  # type: ignore

router = APIRouter(prefix="/api", tags=["imports"])


def _fields(
    status: Optional[str],
    tags: Optional[str],
    category: str,
    ocr_mode: Optional[str],
    ocr_pages: Optional[str],
    auto_reindex: Optional[str],
    relative_path: Optional[str] = None,
) -> Dict[str, str]:
    values = {
        "status": status,
        "tags": tags,
        "category": category,
        "ocr_mode": ocr_mode,
        "ocr_pages": ocr_pages,
        "auto_reindex": auto_reindex,
        "relative_path": relative_path,
    }
    return {key: value for key, value in values.items() if value}


async def _stage_files(
    files: Optional[List[UploadFile]],
    *,
    final: bool,
) -> Tuple[List[Tuple[int, ingest_module.StagedUpload]], List[Dict[str, Any]]]:
    staged: List[Tuple[int, ingest_module.StagedUpload]] = []
    failed: List[Dict[str, Any]] = []
    total_bytes = 0
    max_total = max(imports.max_batch_bytes(), imports.max_pdf_bytes())

    for index, upload in enumerate(files or []):
        try:
            item = await uploads.stage_upload(
                upload,
                final=final,
                max_file_bytes=imports.max_file_bytes(),
                max_pdf_bytes=imports.max_pdf_bytes(),
            )
        except importers_module.IngestError as exc:
            failed.append(
                {
                    "index": index,
                    "original": upload.filename or "未命名文件",
                    "error": str(exc),
                    "code": exc.code,
                }
            )
            continue
        except ingest_module.IngestStorageError as exc:
            failed.append(
                {
                    "index": index,
                    "original": upload.filename or "未命名文件",
                    "error": str(exc),
                    "code": exc.code,
                }
            )
            continue
        except OSError as exc:
            failed.append(
                {
                    "index": index,
                    "original": upload.filename or "未命名文件",
                    "error": f"无法保存上传文件：{exc}",
                    "code": "write_failed",
                }
            )
            continue
        except Exception as exc:
            failed.append(
                {
                    "index": index,
                    "original": upload.filename or "未命名文件",
                    "error": f"上传失败：{exc}",
                    "code": "internal_error",
                }
            )
            continue

        total_bytes += item.size
        if total_bytes > max_total:
            item.cleanup()
            uploads.cleanup_staged([entry for _, entry in staged])
            raise errors.ApiError(
                413,
                f"单批文件总大小超过 "
                f"{max_total // (1024 * 1024) or 1} MB 限制。",
                code="too_large",
            )
        staged.append((index, item))

    return staged, failed


@router.get("/import/formats")
def import_formats() -> dict:
    return imports.capabilities()


@router.post("/import/preview")
async def preview_import(
    files: Optional[List[UploadFile]] = File(default=None),
    status: Optional[str] = Form(default=None),
    tags: Optional[str] = Form(default=None),
    category: str = Form(default=""),
    ocr_mode: Optional[str] = Form(default=None),
    ocr_pages: Optional[str] = Form(default=None),
    auto_reindex: Optional[str] = Form(default=None),
    relative_path: Optional[str] = Form(default=None),
) -> dict:
    if not files:
        raise errors.ApiError(400, "没有选择文件。", code="invalid_request")

    staged, failed = await _stage_files(files, final=False)
    fields = _fields(
        status,
        tags,
        category,
        ocr_mode,
        ocr_pages,
        auto_reindex,
        relative_path,
    )
    try:
        payload = await run_in_threadpool(imports.preview_staged, staged, fields)
    finally:
        uploads.cleanup_staged([item for _, item in staged])

    payload["failed"] = failed + list(payload.get("failed") or [])
    return payload


@router.post("/import")
async def commit_import(
    files: Optional[List[UploadFile]] = File(default=None),
    status: Optional[str] = Form(default=None),
    tags: Optional[str] = Form(default=None),
    category: str = Form(default=""),
    ocr_mode: Optional[str] = Form(default=None),
    ocr_pages: Optional[str] = Form(default=None),
    auto_reindex: Optional[str] = Form(default=None),
    relative_path: Optional[str] = Form(default=None),
    sync: Optional[str] = Form(default=None),
    batch_id: Optional[str] = Form(default=None),
    rag: Any = Depends(get_rag),
    index_task: IndexTask = Depends(get_index_task),
    worker: IngestionWorker = Depends(get_ingestion_worker),
) -> dict:
    if not files:
        raise errors.ApiError(400, "没有选择文件。", code="invalid_request")

    staged, failed = await _stage_files(files, final=True)
    if not staged and not failed:
        raise errors.ApiError(400, "没有选择文件。", code="invalid_request")

    fields = _fields(
        status,
        tags,
        category,
        ocr_mode,
        ocr_pages,
        auto_reindex,
        relative_path,
    )
    batch_id = str(batch_id or "").strip() or f"batch_{uuid.uuid4().hex}"
    result = await run_in_threadpool(
        imports.submit_staged,
        staged,
        fields,
        worker=worker,
        batch_id=batch_id,
    )
    result["failed"] = failed + list(result.get("failed") or [])

    # 非 PDF 默认同步返回，保持旧接口行为；PDF 默认异步，避免长请求超时。
    default_sync = not any(
        str(item.filename).lower().endswith(".pdf") for _, item in staged
    )
    run_sync = imports.parse_bool_field(sync, default_sync)
    if run_sync and result.get("tasks"):
        summary = await run_in_threadpool(worker.wait_for_batch, batch_id)
        result["tasks"] = summary.get("tasks") or []
        from ..services.ingestion import (
            completed_results,
            duplicate_results,
            summarize_failed_tasks,
            task_payload,
        )

        result["tasks"] = [task_payload(task) for task in result["tasks"]]
        result["imported"] = completed_results(result["tasks"])
        result["duplicates"] += duplicate_results(result["tasks"])
        result["failed"] += summarize_failed_tasks(result["tasks"])

    auto_reindex_enabled = bool(result.pop("auto_reindex", True))
    reindex: Dict[str, Any] = {
        "state": "idle",
        "message": "未自动重建索引",
    }
    if result.get("imported") and auto_reindex_enabled:
        reindex = index_task.snapshot()
        if reindex.get("state") == "idle":
            reindex["message"] = "索引重建将在导入任务全部完成后自动开始"
    elif result.get("tasks") and auto_reindex_enabled:
        reindex = {
            "state": "queued",
            "message": "导入任务完成后自动重建索引",
        }
    result["reindex"] = reindex
    return result


@router.post("/classify")
def classify(payload: Dict[str, Any]) -> dict:
    return imports.classify_document(
        str(payload.get("title") or ""),
        str(payload.get("excerpt") or payload.get("text") or ""),
    )
