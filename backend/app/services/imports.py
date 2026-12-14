"""文档导入、OCR 与分类的配置和业务流程。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .. import errors
from .ingestion import task_payload

try:
    from ....src import classify as classify_module
    from ....src import importers as importers_module
    from ....src import ingest as ingest_module
    from ....src import ocr as ocr_module
except ImportError:  # pragma: no cover - 包内导入
    from src import classify as classify_module  # type: ignore
    from src import importers as importers_module  # type: ignore
    from src import ingest as ingest_module  # type: ignore
    from src import ocr as ocr_module  # type: ignore


def configure(rag_module: Any) -> None:
    """把 rag 配置注入导入、OCR、上传任务和分类模块。"""
    imports_root = getattr(
        rag_module,
        "IMPORT_ORIGINAL_DIR",
        importers_module.PROJECT_ROOT / "storage" / "imports",
    )
    ingest_root = getattr(
        rag_module,
        "IMPORT_INGEST_DIR",
        importers_module.PROJECT_ROOT / "storage" / "ingest",
    )
    importers_module.configure(
        enabled=getattr(rag_module, "IMPORT_ENABLED", True),
        kb_dir=getattr(
            rag_module,
            "KB_DIR",
            importers_module.PROJECT_ROOT / "rag_data" / "robot-ops-kb",
        ),
        original_dir=imports_root,
        max_file_bytes=getattr(
            rag_module, "IMPORT_MAX_FILE_BYTES", 20 * 1024 * 1024
        ),
        max_pdf_bytes=getattr(
            rag_module, "IMPORT_MAX_PDF_BYTES", 200 * 1024 * 1024
        ),
        max_files_per_batch=getattr(
            rag_module, "IMPORT_MAX_FILES_PER_BATCH", 10
        ),
        max_batch_bytes=getattr(
            rag_module, "IMPORT_MAX_BATCH_BYTES", 500 * 1024 * 1024
        ),
        max_pdf_pages=getattr(rag_module, "IMPORT_MAX_PDF_PAGES", 500),
        max_text_chars=getattr(
            rag_module, "IMPORT_MAX_TEXT_CHARS", 2_000_000
        ),
        auto_reindex=getattr(rag_module, "IMPORT_AUTO_REINDEX", True),
        default_status=getattr(
            rag_module, "IMPORT_DEFAULT_STATUS", "unmarked"
        ),
    )
    ingest_module.configure(ingest_root)
    ocr_module.configure(
        enabled=getattr(rag_module, "OCR_ENABLED", True),
        host=getattr(rag_module, "HOST", ocr_module.HOST),
        primary_model=getattr(
            rag_module, "OCR_PRIMARY_MODEL", ocr_module.PRIMARY_MODEL
        ),
        secondary_model=getattr(
            rag_module, "OCR_SECONDARY_MODEL", ocr_module.SECONDARY_MODEL
        ),
        default_mode=getattr(rag_module, "OCR_MODE", ocr_module.DEFAULT_MODE),
        dpi=getattr(rag_module, "OCR_DPI", ocr_module.DPI),
        min_page_chars=getattr(
            rag_module, "OCR_MIN_PAGE_CHARS", ocr_module.MIN_PAGE_CHARS
        ),
        max_pages=getattr(
            rag_module, "OCR_MAX_PAGES", ocr_module.MAX_PAGES
        ),
        max_compare_pages=getattr(
            rag_module,
            "OCR_MAX_COMPARE_PAGES",
            ocr_module.MAX_COMPARE_PAGES,
        ),
        timeout_seconds=getattr(
            rag_module, "OCR_TIMEOUT_SECONDS", ocr_module.TIMEOUT_SECONDS
        ),
        keep_alive=getattr(
            rag_module, "OCR_KEEP_ALIVE", ocr_module.KEEP_ALIVE
        ),
    )
    classify_module.configure(
        enabled=getattr(rag_module, "CLASSIFY_ENABLED", True),
        host=getattr(rag_module, "HOST", classify_module.HOST),
        model=getattr(rag_module, "CLASSIFY_MODEL", classify_module.MODEL),
        timeout_seconds=getattr(
            rag_module,
            "CLASSIFY_TIMEOUT_SECONDS",
            classify_module.TIMEOUT_SECONDS,
        ),
        require_confirmation=getattr(
            rag_module,
            "CLASSIFY_REQUIRE_CONFIRMATION",
            classify_module.REQUIRE_CONFIRMATION,
        ),
    )


def forget_source(source: str) -> None:
    importers_module.forget_source(source)
    ingest_module.forget_source(source)


def max_text_chars() -> int:
    return int(getattr(importers_module, "MAX_TEXT_CHARS", 2_000_000))


def max_file_bytes() -> int:
    return int(
        getattr(importers_module, "MAX_FILE_BYTES", 20 * 1024 * 1024)
    )


def max_pdf_bytes() -> int:
    return int(
        getattr(importers_module, "MAX_PDF_BYTES", 200 * 1024 * 1024)
    )


def max_batch_bytes() -> int:
    return int(
        getattr(importers_module, "MAX_BATCH_BYTES", 100 * 1024 * 1024)
    )


def max_files_per_batch() -> int:
    return int(getattr(importers_module, "MAX_FILES_PER_BATCH", 10))


def parse_bool_field(value: Any, fallback: bool) -> bool:
    if value is None:
        return fallback
    lowered = str(value).strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise errors.ApiError(
        400,
        "布尔字段必须是 true/false、1/0、yes/no 或 on/off。",
        code="invalid_request",
    )


def capabilities() -> Dict[str, Any]:
    payload = importers_module.get_capabilities()
    payload["classification"] = classify_module.get_capabilities()
    payload["upload"] = {
        "chunked": True,
        "chunk_size": int(ingest_module.DEFAULT_CHUNK_SIZE),
        "min_chunk_size": int(ingest_module.MIN_CHUNK_SIZE),
        "max_chunk_size": int(ingest_module.MAX_CHUNK_SIZE),
        "session_ttl_hours": int(ingest_module.UPLOAD_SESSION_TTL_HOURS),
    }
    return payload


def import_capabilities() -> Dict[str, Any]:
    return importers_module.get_capabilities()


def classify_document(title: str, excerpt: str) -> Dict[str, Any]:
    title = str(title or "").strip()[:200]
    excerpt = str(excerpt or "").strip()
    if len(excerpt) > 20_000:
        excerpt = excerpt[:20_000]
    try:
        return classify_module.classify_document(title, excerpt)
    except classify_module.ClassifyError as exc:
        if exc.code == "classify_disabled":
            status = 403
        elif exc.code == "invalid_request":
            status = 400
        else:
            status = 503
        raise errors.ApiError(status, str(exc), code=exc.code) from exc
    except Exception as exc:
        raise errors.ApiError(
            502, f"自动分类失败：{exc}", code="classify_failed"
        ) from exc


def prepare_import(
    filename: str,
    data: bytes,
    *,
    status: Optional[str],
    tags: Optional[str],
    category: str,
    ocr_mode: str,
    ocr_pages: Optional[str],
    write: bool,
) -> Dict[str, Any]:
    return importers_module.prepare_import(
        filename,
        data,
        status=status,
        tags=tags,
        category=category,
        ocr_mode=ocr_mode if write else "off",
        ocr_pages=ocr_pages if write else None,
        allow_no_text=not write,
    )


def run_import(
    files: Sequence[Tuple[str, bytes]],
    fields: Mapping[str, str],
    *,
    write: bool,
) -> Dict[str, Any]:
    """预览或写入一批文件，返回与旧版 Web API 一致的载荷。"""
    if not importers_module.ENABLED:
        raise errors.ApiError(
            403,
            "文档导入功能已禁用，请检查 [import] enabled 配置。",
            code="import_disabled",
        )

    if not files:
        raise errors.ApiError(
            400, "没有选择文件。", code="invalid_request"
        )

    max_files = max_files_per_batch()
    if len(files) > max_files:
        raise errors.ApiError(
            413,
            f"单批最多导入 {max_files} 个文件。",
            code="too_many_files",
        )

    total_bytes = sum(len(data) for _, data in files)
    if total_bytes > max_batch_bytes():
        raise errors.ApiError(
            413, "单批文件总大小超过限制。", code="too_large"
        )

    auto_reindex = parse_bool_field(
        fields.get("auto_reindex"), importers_module.AUTO_REINDEX
    )
    status = fields.get("status") or None
    tags = fields.get("tags") or None
    category = fields.get("category") or ""
    ocr_mode = fields.get("ocr_mode") or ocr_module.DEFAULT_MODE
    ocr_pages = fields.get("ocr_pages") or None

    imported: List[Dict[str, Any]] = []
    duplicates: List[Dict[str, Any]] = []
    previews: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []

    for index, (filename, data) in enumerate(files):
        try:
            prepared = prepare_import(
                filename,
                data,
                status=status,
                tags=tags,
                category=category,
                ocr_mode=ocr_mode,
                ocr_pages=ocr_pages,
                write=write,
            )
        except importers_module.IngestError as exc:
            failed.append(
                {
                    "index": index,
                    "original": filename,
                    "error": str(exc),
                    "code": exc.code,
                }
            )
            continue
        except Exception as exc:
            failed.append(
                {
                    "index": index,
                    "original": filename,
                    "error": f"解析失败：{exc}",
                    "code": "internal_error",
                }
            )
            continue

        if not write:
            previews.append(
                {
                    "index": index,
                    "original": prepared["original"],
                    "title": prepared["title"],
                    "format": prepared["format"],
                    "chars": prepared["chars"],
                    "pages": prepared["pages"],
                    "size": prepared["size"],
                    "warnings": prepared["warnings"],
                    "preview": prepared["preview"],
                    "preview_truncated": prepared["preview_truncated"],
                    "ocr_requested": ocr_mode if ocr_mode != "off" else "",
                    "ocr_pending": prepared.get("ocr_pending", False),
                }
            )
            continue

        try:
            result = importers_module.commit_import(prepared, data)
        except importers_module.IngestError as exc:
            failed.append(
                {
                    "original": prepared["original"],
                    "error": str(exc),
                    "code": exc.code,
                }
            )
            continue
        except OSError as exc:
            failed.append(
                {
                    "original": prepared["original"],
                    "error": f"写入知识库失败：{exc}",
                    "code": "write_failed",
                }
            )
            continue

        result["warnings"] = prepared["warnings"]
        if result.get("duplicate"):
            duplicates.append(result)
        else:
            imported.append(result)

    if not write:
        return {
            "files": previews,
            "failed": failed,
            "limits": import_capabilities()["limits"],
        }

    return {
        "imported": imported,
        "duplicates": duplicates,
        "failed": failed,
        "auto_reindex": auto_reindex,
    }


def _import_options(fields: Mapping[str, str]) -> Dict[str, Any]:
    return {
        "status": fields.get("status") or None,
        "tags": fields.get("tags") or None,
        "category": fields.get("category") or "",
        "ocr_mode": fields.get("ocr_mode") or ocr_module.DEFAULT_MODE,
        "ocr_pages": fields.get("ocr_pages") or None,
        "auto_reindex": parse_bool_field(
            fields.get("auto_reindex"), importers_module.AUTO_REINDEX
        ),
    }


def preview_staged(
    items: Sequence[Tuple[int, ingest_module.StagedUpload]],
    fields: Mapping[str, str],
) -> Dict[str, Any]:
    """预览已经流式落盘的文件；不写入知识库，也不调用 OCR。"""
    previews: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []

    for index, item in items:
        try:
            prepared = importers_module.prepare_import_file(
                item.path,
                item.filename,
                digest=item.digest,
                status=fields.get("status") or None,
                tags=fields.get("tags") or None,
                category=fields.get("category") or "",
                ocr_mode="off",
                allow_no_text=True,
            )
        except importers_module.IngestError as exc:
            failed.append(
                {
                    "index": index,
                    "original": item.filename,
                    "error": str(exc),
                    "code": exc.code,
                }
            )
            continue
        except Exception as exc:
            failed.append(
                {
                    "index": index,
                    "original": item.filename,
                    "error": f"解析失败：{exc}",
                    "code": "internal_error",
                }
            )
            continue

        previews.append(
            {
                "index": index,
                "original": prepared["original"],
                "title": prepared["title"],
                "format": prepared["format"],
                "chars": prepared["chars"],
                "pages": prepared["pages"],
                "size": prepared["size"],
                "warnings": prepared["warnings"],
                "preview": prepared["preview"],
                "preview_truncated": prepared["preview_truncated"],
                "ocr_requested": "",
                "ocr_pending": prepared.get("ocr_pending", False),
                "sha256": prepared["sha256"],
            }
        )

    return {
        "files": previews,
        "failed": failed,
        "limits": import_capabilities()["limits"],
    }


def _discard_staged(item: ingest_module.StagedUpload) -> None:
    item.cleanup()
    # 分片上传会额外有 session 记录；普通 multipart 上传时该 id 不存在。
    ingest_module.cancel_upload_session(item.document_id)


def _duplicate_payload(
    item: ingest_module.StagedUpload,
    entry: Mapping[str, Any],
) -> Dict[str, Any]:
    return {
        "document_id": entry.get("document_id") or entry.get("id"),
        "filename": item.filename,
        "source": entry.get("source") or "",
        "title": entry.get("title") or Path(item.filename).stem,
        "original": entry.get("original") or item.filename,
        "imported_at": entry.get("imported_at") or entry.get("created_at"),
        "size": item.size,
        "sha256": item.digest,
        "warnings": [],
    }


def submit_staged(
    items: Sequence[Tuple[int, ingest_module.StagedUpload]],
    fields: Mapping[str, str],
    *,
    worker: Any,
    batch_id: str,
) -> Dict[str, Any]:
    """登记异步导入任务；哈希重复的文件直接跳过。"""
    if not getattr(worker, "enabled", True):
        for _, item in items:
            _discard_staged(item)
        raise errors.ApiError(
            503,
            "后台导入 Worker 已禁用，请在 [import] worker_enabled 中启用。",
            code="worker_disabled",
        )

    options = _import_options(fields)
    relative_path = str(fields.get("relative_path") or "")
    duplicates: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []
    tasks: List[Dict[str, Any]] = []
    seen_hashes: Dict[str, ingest_module.StagedUpload] = {}

    for index, item in items:
        entry = ingest_module.find_document_by_hash(item.digest)
        if entry is not None:
            source = str(entry.get("source") or "")
            if not source or not (importers_module.KB_DIR / source).is_file():
                entry = None
        if entry is None:
            entry = importers_module.find_imported(item.digest)
        if entry is None and item.digest in seen_hashes:
            first = seen_hashes[item.digest]
            entry = {
                "filename": first.filename,
                "source": "",
                "title": Path(first.filename).stem,
                "original": first.filename,
                "document_id": first.document_id,
            }
        if entry:
            duplicates.append(_duplicate_payload(item, entry))
            _discard_staged(item)
            continue
        seen_hashes[item.digest] = item

        item_options = dict(options)
        existing = ingest_module.find_document_by_key(
            item.filename, relative_path
        )
        if existing is not None:
            existing_source = str(existing.get("source") or "")
            if (
                existing_source
                and (importers_module.KB_DIR / existing_source).is_file()
                and str(existing.get("file_hash") or "") != item.digest
            ):
                item_options["replaces_source"] = existing_source
                item_options["replaces_document_id"] = existing.get("id")

        try:
            task = worker.submit(
                item,
                options=item_options,
                batch_id=batch_id,
                relative_path=relative_path,
            )
        except Exception as exc:
            failed.append(
                {
                    "index": index,
                    "original": item.filename,
                    "error": f"登记导入任务失败：{exc}",
                    "code": "ingest_failed",
                }
            )
            _discard_staged(item)
            continue

        tasks.append(task_payload(task))

    return {
        "batch_id": batch_id,
        "tasks": tasks,
        "imported": [],
        "duplicates": duplicates,
        "failed": failed,
        "auto_reindex": bool(options.get("auto_reindex", True)),
    }
