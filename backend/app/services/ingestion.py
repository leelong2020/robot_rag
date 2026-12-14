"""后台文档导入 Worker。

当前部署没有 Celery/Redis，Worker 用单进程守护线程模拟同样的流水线：

    uploaded -> validating -> parsing / ocr -> committing -> completed

任务状态写入 SQLite；每页解析/OCR 结果写入 JSONL 断点。服务重启后
``recover_tasks`` 会把 running 任务放回队列，Worker 从未完成的页面继续。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from .indexer import IndexTask, iso_now

try:
    from ....src import importers as importers_module
    from ....src import ingest as ingest_module
    from ....src import ocr as ocr_module
except ImportError:  # pragma: no cover - 包内导入
    from src import importers as importers_module  # type: ignore
    from src import ingest as ingest_module  # type: ignore
    from src import ocr as ocr_module  # type: ignore

TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
RETRYABLE_CODES = {
    "ocr_unavailable",
    "ocr_render_failed",
    "write_failed",
}
CHECKPOINT_SIGNATURE_VERSION = "page-checkpoint-v1"


def _json_loads(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        payload = json.loads(str(value or "{}"))
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def checkpoint_signature(options: Mapping[str, Any]) -> str:
    """解析配置变化时不能复用旧断点，否则会读到错误的 OCR 结果。"""
    payload = {
        "version": CHECKPOINT_SIGNATURE_VERSION,
        "ocr_mode": options.get("ocr_mode") or "off",
        "ocr_pages": options.get("ocr_pages") or "",
        "primary_model": getattr(ocr_module, "PRIMARY_MODEL", ""),
        "secondary_model": getattr(ocr_module, "SECONDARY_MODEL", ""),
        "dpi": getattr(ocr_module, "DPI", 0),
        "min_page_chars": getattr(ocr_module, "MIN_PAGE_CHARS", 0),
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]


def task_payload(task: Mapping[str, Any]) -> Dict[str, Any]:
    options = _json_loads(task.get("options"))
    result = _json_loads(task.get("result"))
    total_pages = int(task.get("total_pages") or 0)
    parsed_pages = int(task.get("parsed_pages") or 0)
    return {
        "task_id": task.get("id"),
        "batch_id": task.get("batch_id"),
        "document_id": task.get("document_id"),
        "filename": task.get("filename"),
        "relative_path": task.get("relative_path") or "",
        "status": task.get("status"),
        "stage": task.get("stage"),
        "progress": round(float(task.get("progress") or 0.0), 2),
        "details": {
            "total_pages": total_pages,
            "parsed_pages": parsed_pages,
            "total_chars": int(task.get("total_chars") or 0),
            "retry_count": int(task.get("retry_count") or 0),
        },
        "retry_count": int(task.get("retry_count") or 0),
        "error_message": task.get("error_message") or "",
        "options": {
            key: options.get(key)
            for key in (
                "status",
                "tags",
                "category",
                "ocr_mode",
                "ocr_pages",
                "auto_reindex",
            )
            if key in options
        },
        "result": result,
        "created_at": task.get("created_at"),
        "started_at": task.get("started_at"),
        "finished_at": task.get("finished_at"),
    }


class IngestionWorker:
    def __init__(
        self,
        rag_module: Any,
        index_task: IndexTask,
        *,
        max_retries: int = 2,
    ) -> None:
        self.rag = rag_module
        self.index_task = index_task
        self.max_retries = max(0, int(max_retries))
        self._thread: Optional[threading.Thread] = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._start_lock = threading.Lock()
        self._pending_index = False
        self._last_error = ""

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(getattr(self.rag, "IMPORT_WORKER_ENABLED", True))

    def start(self) -> None:
        if not self.enabled:
            return
        with self._start_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            ingest_module.recover_tasks()
            self._stop.clear()
            thread = threading.Thread(
                target=self._loop,
                name="rag-ingestion-worker",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    # ------------------------------------------------------------------
    # 提交与查询
    # ------------------------------------------------------------------
    def submit(
        self,
        staged: ingest_module.StagedUpload,
        *,
        options: Mapping[str, Any],
        batch_id: Optional[str] = None,
        relative_path: str = "",
    ) -> Dict[str, Any]:
        payload = dict(options)
        payload["checkpoint_signature"] = checkpoint_signature(payload)
        task = ingest_module.create_task(
            batch_id=batch_id or f"batch_{uuid.uuid4().hex}",
            document_id=staged.document_id,
            filename=staged.filename,
            file_hash=staged.digest,
            file_size=staged.size,
            storage_path=str(staged.path),
            options=payload,
            relative_path=relative_path,
            max_retries=self.max_retries,
        )
        self.start()
        self._wake.set()
        return task

    def wait_for_batch(
        self,
        batch_id: str,
        *,
        timeout: float = 3600.0,
        interval: float = 0.1,
    ) -> Dict[str, Any]:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            summary = ingest_module.batch_statistics(batch_id)
            tasks = summary.get("tasks") or []
            if all(task.get("status") in TERMINAL_STATUSES for task in tasks):
                return summary
            if time.monotonic() >= deadline:
                summary["timeout"] = True
                return summary
            self.start()
            time.sleep(interval)

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                task = ingest_module.claim_next_task()
            except Exception as exc:  # 数据库被替换/清理时不要让线程退出
                self._last_error = f"读取导入任务失败：{exc}"
                self._wake.wait(timeout=1.0)
                self._wake.clear()
                continue
            if task is None:
                if self._pending_index:
                    self._trigger_reindex()
                self._wake.wait(timeout=1.0)
                self._wake.clear()
                continue
            self._process(task)

    def _trigger_reindex(self) -> None:
        self._pending_index = False
        try:
            self.index_task.request(self.rag)
        except Exception as exc:  # 索引失败不能影响已完成的导入任务
            self._last_error = f"自动重建索引失败：{exc}"

    # ------------------------------------------------------------------
    # 单个任务
    # ------------------------------------------------------------------
    def _process(self, task: Mapping[str, Any]) -> None:
        task_id = str(task["id"])
        document_id = str(task["document_id"])
        options = _json_loads(task.get("options"))
        path = Path(str(task.get("storage_path") or ""))
        total_pages = 0
        seen_pages: set[int] = set()
        last_db_update = 0.0
        checkpoint = ingest_module.checkpoint_path(document_id, task_id)
        meta_path = checkpoint.with_suffix(".json")

        try:
            ingest_module.update_task(
                task_id, stage="validating", progress=2.0, error_message=""
            )
            if not path.is_file():
                raise importers_module.IngestError(
                    f"上传文件不存在：{path}", "upload_missing"
                )

            # 解析配置变化后旧断点不可复用。
            signature = str(options.get("checkpoint_signature") or "")
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
            if meta and str(meta.get("signature") or "") != signature:
                checkpoint.unlink(missing_ok=True)
                meta_path.unlink(missing_ok=True)
                meta = {}
            if not meta:
                # 没有签名侧车文件时不知道旧断点属于哪套解析配置，直接丢弃。
                checkpoint.unlink(missing_ok=True)
                ingest_module.write_json_atomic(
                    meta_path, {"signature": signature}
                )

            resume = ingest_module.read_page_checkpoint(checkpoint)
            seen_pages.update(resume.keys())
            if resume:
                ingest_module.update_task(
                    task_id,
                    stage="parsing",
                    progress=5.0,
                    parsed_pages=len(resume),
                    error_message="",
                )

            def on_page(record: Mapping[str, Any]) -> None:
                nonlocal last_db_update
                ingest_module.append_page_checkpoint(checkpoint, record)
                number = int(record.get("page_number") or 0)
                if number > 0:
                    seen_pages.add(number)
                now = time.monotonic()
                if (
                    total_pages
                    and (
                        now - last_db_update >= 0.5
                        or len(seen_pages) == total_pages
                    )
                ):
                    last_db_update = now
                    ingest_module.update_task(
                        task_id,
                        parsed_pages=len(seen_pages),
                        progress=min(85.0, 5.0 + 80.0 * len(seen_pages) / total_pages),
                    )

            def on_progress(page: int, total: int, stage: str) -> None:
                nonlocal total_pages
                if total > 0:
                    total_pages = total
                if stage == "extracting":
                    progress = min(20.0, 2.0 + 18.0 * page / max(1, total))
                else:
                    progress = min(85.0, 20.0 + 65.0 * page / max(1, total))
                ingest_module.update_task(
                    task_id,
                    stage="ocr" if stage == "ocr" else "parsing",
                    progress=progress,
                    total_pages=total_pages,
                    parsed_pages=len(seen_pages),
                )

            prepared = importers_module.prepare_import_file(
                path,
                str(task.get("filename") or path.name),
                digest=str(task.get("file_hash") or "") or None,
                status=options.get("status"),
                tags=options.get("tags"),
                category=str(options.get("category") or ""),
                title=options.get("title"),
                ocr_mode=options.get("ocr_mode") or "off",
                ocr_pages=options.get("ocr_pages"),
                allow_no_text=False,
                resume_records=resume,
                on_page=on_page,
                on_progress=on_progress,
            )

            ingest_module.update_task(
                task_id,
                stage="committing",
                progress=90.0,
                total_pages=int(prepared.get("pages") or total_pages or 0),
                parsed_pages=len(seen_pages) or int(prepared.get("pages") or 0),
                total_chars=int(prepared.get("chars") or 0),
            )

            pages_dir = ingest_module.documents_dir(document_id)
            result = importers_module.commit_import(
                prepared,
                source_path=path,
                pages_dir=pages_dir,
                document_id=document_id,
                relative_path=str(task.get("relative_path") or ""),
                target_source=options.get("replaces_source"),
            )

            if result.get("duplicate"):
                # 竞态下另一个任务完成了同一哈希，当前上传文件可以删除。
                try:
                    path.unlink()
                    path.parent.rmdir()
                except OSError:
                    pass
            else:
                ingest_module.record_document(
                    document_id=document_id,
                    filename=str(task.get("filename") or path.name),
                    original_filename=str(prepared.get("original") or path.name),
                    file_hash=str(task.get("file_hash") or ""),
                    file_size=int(task.get("file_size") or 0),
                    page_count=int(prepared.get("pages") or 0),
                    storage_path=str(path),
                    source=str(result.get("source") or ""),
                    pages_dir=str(result.get("pages_dir") or pages_dir),
                    relative_path=str(task.get("relative_path") or ""),
                )
                replaced_id = str(options.get("replaces_document_id") or "")
                if replaced_id and replaced_id != document_id:
                    ingest_module.mark_superseded(replaced_id, document_id)

            ingest_module.cleanup_checkpoint(document_id, task_id)
            ingest_module.update_task(
                task_id,
                status="completed",
                stage="completed",
                progress=100.0,
                total_pages=int(prepared.get("pages") or total_pages or 0),
                parsed_pages=int(prepared.get("pages") or len(seen_pages) or 0),
                total_chars=int(prepared.get("chars") or 0),
                result=result,
                finished_at=iso_now(),
                error_message="",
            )
            if bool(options.get("auto_reindex", True)) and not result.get(
                "duplicate"
            ):
                self._pending_index = True
            self._wake.set()
        except importers_module.IngestError as exc:
            self._fail_or_retry(
                task_id,
                str(exc),
                code=getattr(exc, "code", "invalid_document"),
            )
        except (OSError, RuntimeError) as exc:
            self._fail_or_retry(task_id, f"导入失败：{exc}", code="write_failed")
        except Exception as exc:  # 后台线程不能把异常抛给 HTTP 客户端
            self._fail_or_retry(task_id, f"导入失败：{exc}", code="internal_error")

    def _fail_or_retry(self, task_id: str, message: str, *, code: str) -> None:
        task = ingest_module.get_task(task_id) or {}
        retry_count = int(task.get("retry_count") or 0)
        retryable = code in RETRYABLE_CODES or code in {
            "write_failed",
            "internal_error",
        }
        if retryable and retry_count < int(task.get("max_retries") or self.max_retries):
            ingest_module.update_task(
                task_id,
                status="queued",
                stage="uploaded",
                progress=0.0,
                retry_count=retry_count + 1,
                error_message=message,
                finished_at=None,
            )
            time.sleep(min(2.0, 0.2 * (retry_count + 1)))
            self._wake.set()
            return

        ingest_module.update_task(
            task_id,
            status="failed",
            stage=task.get("stage") or "parsing",
            error_message=message,
            finished_at=iso_now(),
        )


def summarize_failed_tasks(tasks: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    failed: List[Dict[str, Any]] = []
    for task in tasks:
        if task.get("status") != "failed":
            continue
        task_id = task.get("task_id") or task.get("id")
        failed.append(
            {
                "index": task_id,
                "task_id": task_id,
                "original": task.get("filename"),
                "error": task.get("error_message") or "导入失败。",
                "code": "ingest_failed",
            }
        )
    return failed


def completed_results(tasks: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for task in tasks:
        if task.get("status") != "completed":
            continue
        result = _json_loads(task.get("result"))
        if result and not result.get("duplicate"):
            results.append(result)
    return results


def duplicate_results(tasks: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for task in tasks:
        if task.get("status") != "completed":
            continue
        result = _json_loads(task.get("result"))
        if result.get("duplicate"):
            results.append(result)
    return results
