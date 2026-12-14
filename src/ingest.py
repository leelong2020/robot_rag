#!/usr/bin/env python3
"""PDF 上传与导入任务的持久化基础设施。

这个模块只负责“文件和任务状态”，不解析 PDF、不调用 OCR：

- ``uploads/{document_id}/source.pdf``：流式上传后的原始文件；
- ``processing/{document_id}/``：解析/OCR 的断点文件；
- ``documents/{document_id}/``：完成后的逐页 Markdown 和清单；
- ``ingest.db``：SQLite 任务与文档元数据。

SQLite 只是当前单机部署的状态源；API 进程和后台 Worker 通过同一个
数据库协调，不依赖进程内内存。这样服务重启后未完成的任务可以继续。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent

ROOT = PROJECT_ROOT / "storage" / "ingest"
DB_NAME = "ingest.db"
UPLOAD_SUBDIR = "uploads"
PROCESSING_SUBDIR = "processing"
DOCUMENTS_SUBDIR = "documents"
TMP_SUBDIR = "tmp"

_CHUNK_SIZE = 1024 * 1024
_HEADER_BYTES = 8
_MAGIC = {
    ".pdf": (b"%PDF", "PDF 文件头不匹配，请确认文件没有损坏。"),
    ".docx": (b"PK\x03\x04", "DOCX 文件头不匹配，请确认文件没有损坏。"),
}

TASK_STATUSES = {
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
}
TASK_STAGES = {
    "uploaded",
    "validating",
    "parsing",
    "ocr",
    "chunking",
    "committing",
    "indexing",
    "completed",
}

_DB_LOCK = threading.Lock()
_DB_INITIALIZED: set[str] = set()


class IngestStorageError(ValueError):
    """上传或任务状态层的可预期错误。"""

    def __init__(self, message: str, code: str = "ingest_failed") -> None:
        super().__init__(message)
        self.code = code


def configure(root: Path | str | None = None) -> None:
    """切换存储根目录；测试和不同部署环境可注入临时目录。"""
    global ROOT
    if root is not None:
        ROOT = Path(root).expanduser()
    _ensure_dirs()


def root_dir() -> Path:
    return Path(ROOT)


def _ensure_dirs() -> None:
    for name in (UPLOAD_SUBDIR, PROCESSING_SUBDIR, DOCUMENTS_SUBDIR, TMP_SUBDIR):
        (Path(ROOT) / name).mkdir(parents=True, exist_ok=True)


def uploads_dir(document_id: str) -> Path:
    path = Path(ROOT) / UPLOAD_SUBDIR / str(document_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def processing_dir(document_id: str) -> Path:
    path = Path(ROOT) / PROCESSING_SUBDIR / str(document_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def documents_dir(document_id: str) -> Path:
    path = Path(ROOT) / DOCUMENTS_SUBDIR / str(document_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def document_pages_dir(document_id: str) -> Path:
    path = documents_dir(document_id) / "pages"
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    _ensure_dirs()
    return Path(ROOT) / DB_NAME


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    path = db_path()
    connection = sqlite3.connect(str(path), timeout=15.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    return connection


_SCHEMA = """
CREATE TABLE IF NOT EXISTS upload_sessions (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    relative_path TEXT NOT NULL DEFAULT '',
    total_size INTEGER NOT NULL,
    chunk_size INTEGER NOT NULL,
    total_chunks INTEGER NOT NULL,
    status TEXT NOT NULL,
    file_hash TEXT NOT NULL DEFAULT '',
    document_id TEXT NOT NULL DEFAULT '',
    storage_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS upload_parts (
    upload_id TEXT NOT NULL,
    part_number INTEGER NOT NULL,
    size INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (upload_id, part_number)
);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    relative_path TEXT NOT NULL DEFAULT '',
    file_hash TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    pages_dir TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_hash
    ON documents(file_hash);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    relative_path TEXT NOT NULL DEFAULT '',
    file_hash TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    storage_path TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0,
    total_pages INTEGER NOT NULL DEFAULT 0,
    parsed_pages INTEGER NOT NULL DEFAULT 0,
    total_chars INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 2,
    error_message TEXT NOT NULL DEFAULT '',
    options TEXT NOT NULL DEFAULT '{}',
    result TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_tasks_batch ON tasks(batch_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, created_at);
CREATE INDEX IF NOT EXISTS idx_upload_sessions_status
    ON upload_sessions(status, created_at);
"""

_TASK_COLUMNS = {
    "status",
    "stage",
    "progress",
    "total_pages",
    "parsed_pages",
    "total_chars",
    "retry_count",
    "max_retries",
    "error_message",
    "result",
    "started_at",
    "finished_at",
    "storage_path",
    "options",
}


def init_db() -> None:
    key = str(db_path())
    if key in _DB_INITIALIZED:
        return
    with _DB_LOCK:
        if key in _DB_INITIALIZED:
            return
        connection = _connect()
        try:
            connection.executescript(_SCHEMA)
            connection.commit()
        finally:
            connection.close()
        _DB_INITIALIZED.add(key)


def _row_to_dict(row: sqlite3.Row | None) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    payload = dict(row)
    for key in ("options", "result"):
        try:
            payload[key] = json.loads(payload.get(key) or "{}")
        except ValueError:
            payload[key] = {}
    return payload


def create_task(
    *,
    batch_id: str,
    document_id: str,
    filename: str,
    file_hash: str,
    file_size: int,
    storage_path: str,
    options: Optional[Mapping[str, Any]] = None,
    relative_path: str = "",
    max_retries: int = 2,
) -> Dict[str, Any]:
    init_db()
    task_id = f"task_{uuid.uuid4().hex}"
    now = _now()
    connection = _connect()
    try:
        connection.execute(
            "INSERT INTO tasks ("
            "id, batch_id, document_id, filename, relative_path, file_hash, "
            "file_size, storage_path, status, stage, progress, max_retries, "
            "options, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                batch_id,
                document_id,
                filename,
                relative_path,
                file_hash,
                int(file_size),
                storage_path,
                "queued",
                "uploaded",
                0.0,
                max(0, int(max_retries)),
                json.dumps(dict(options or {}), ensure_ascii=False),
                now,
                now,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return get_task(task_id) or {}


def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT * FROM tasks WHERE id = ?", (str(task_id),)
        ).fetchone()
    finally:
        connection.close()
    return _row_to_dict(row)


def list_tasks(
    *,
    batch_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    init_db()
    clauses: List[str] = []
    values: List[Any] = []
    if batch_id:
        clauses.append("batch_id = ?")
        values.append(str(batch_id))
    if status:
        clauses.append("status = ?")
        values.append(str(status))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    connection = _connect()
    try:
        rows = connection.execute(
            f"SELECT * FROM tasks {where} ORDER BY created_at, id LIMIT ?",
            (*values, max(1, min(int(limit), 1000))),
        ).fetchall()
    finally:
        connection.close()
    return [_row_to_dict(row) for row in rows if row is not None]


def update_task(task_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    init_db()
    updates = {key: value for key, value in fields.items() if key in _TASK_COLUMNS}
    if not updates:
        return get_task(task_id)
    for key in ("result", "options"):
        if key in updates and not isinstance(updates[key], str):
            updates[key] = json.dumps(updates[key], ensure_ascii=False)
    updates["updated_at"] = _now()
    columns = ", ".join(f"{key} = ?" for key in updates)
    values = list(updates.values()) + [str(task_id)]
    connection = _connect()
    try:
        connection.execute(
            f"UPDATE tasks SET {columns} WHERE id = ?", values
        )
        connection.commit()
    finally:
        connection.close()
    return get_task(task_id)


def claim_next_task() -> Optional[Dict[str, Any]]:
    """原子地取最早的 queued 任务并标记为 running。"""
    init_db()
    with _DB_LOCK:
        connection = _connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM tasks WHERE status = 'queued' "
                "ORDER BY created_at, id LIMIT 1"
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            now = _now()
            connection.execute(
                "UPDATE tasks SET status = 'running', stage = 'validating', "
                "progress = 0, started_at = COALESCE(started_at, ?), "
                "updated_at = ?, finished_at = NULL, error_message = '' "
                "WHERE id = ?",
                (now, now, row["id"]),
            )
            connection.commit()
            task_id = str(row["id"])
        finally:
            connection.close()
    return get_task(task_id)


def requeue_task(
    task_id: str,
    *,
    error_message: str = "",
    increment_retry: bool = False,
) -> Optional[Dict[str, Any]]:
    task = get_task(task_id)
    if task is None:
        return None
    retry_count = int(task.get("retry_count") or 0)
    if increment_retry:
        retry_count += 1
    return update_task(
        task_id,
        status="queued",
        stage="uploaded",
        progress=0.0,
        retry_count=retry_count,
        error_message=str(error_message or ""),
        finished_at=None,
    )


def recover_tasks() -> int:
    """服务重启后把中断的 running 任务放回队列。"""
    init_db()
    connection = _connect()
    try:
        cursor = connection.execute(
            "UPDATE tasks SET status = 'queued', stage = 'uploaded', "
            "progress = 0, error_message = ?, updated_at = ?, finished_at = NULL "
            "WHERE status = 'running'",
            ("服务已重启，任务将从未完成的页面继续。", _now()),
        )
        connection.commit()
        return int(cursor.rowcount or 0)
    finally:
        connection.close()


def batch_statistics(batch_id: str) -> Dict[str, Any]:
    tasks = list_tasks(batch_id=batch_id, limit=1000)
    statistics = {
        "total": len(tasks),
        "queued": 0,
        "running": 0,
        "completed": 0,
        "failed": 0,
        "cancelled": 0,
    }
    progress = 0.0
    for task in tasks:
        status = str(task.get("status") or "queued")
        if status in statistics:
            statistics[status] += 1
        progress += float(task.get("progress") or 0.0)
    if tasks:
        progress /= len(tasks)
    if not tasks:
        status = "empty"
    elif statistics["running"]:
        status = "processing"
    elif statistics["queued"]:
        status = "queued"
    elif statistics["failed"]:
        status = "failed" if statistics["completed"] == 0 else "partial"
    else:
        status = "completed"
    return {
        "batch_id": batch_id,
        "status": status,
        "statistics": statistics,
        "progress": round(progress, 2),
        "tasks": tasks,
    }


def record_document(
    *,
    document_id: str,
    filename: str,
    original_filename: str,
    file_hash: str,
    file_size: int,
    page_count: int,
    storage_path: str,
    source: str,
    pages_dir: str,
    relative_path: str = "",
) -> Dict[str, Any]:
    init_db()
    now = _now()
    connection = _connect()
    try:
        connection.execute(
            "INSERT INTO documents ("
            "id, filename, original_filename, relative_path, file_hash, "
            "file_size, page_count, status, storage_path, source, pages_dir, "
            "created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "filename = excluded.filename, "
            "original_filename = excluded.original_filename, "
            "relative_path = excluded.relative_path, "
            "file_hash = excluded.file_hash, "
            "file_size = excluded.file_size, "
            "page_count = excluded.page_count, "
            "status = excluded.status, "
            "storage_path = excluded.storage_path, "
            "source = excluded.source, "
            "pages_dir = excluded.pages_dir, "
            "updated_at = excluded.updated_at",
            (
                document_id,
                filename,
                original_filename,
                relative_path,
                file_hash,
                int(file_size),
                int(page_count),
                "completed",
                storage_path,
                source,
                pages_dir,
                now,
                now,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return get_document(document_id) or {}


def get_document(document_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT * FROM documents WHERE id = ?", (str(document_id),)
        ).fetchone()
    finally:
        connection.close()
    return dict(row) if row is not None else None


def find_document_by_hash(file_hash: str) -> Optional[Dict[str, Any]]:
    init_db()
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT * FROM documents WHERE file_hash = ? AND status = 'completed'",
            (str(file_hash),),
        ).fetchone()
    finally:
        connection.close()
    return dict(row) if row is not None else None


def find_document_by_key(
    filename: str, relative_path: str = ""
) -> Optional[Dict[str, Any]]:
    """按原始文件名和逻辑目录查找当前有效文档，用于版本替换。"""
    init_db()
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT * FROM documents WHERE filename = ? "
            "AND relative_path = ? AND status = 'completed' "
            "ORDER BY updated_at DESC LIMIT 1",
            (str(filename), str(relative_path or "")),
        ).fetchone()
    finally:
        connection.close()
    return dict(row) if row is not None else None


def mark_superseded(document_id: str, superseded_by: str) -> None:
    """把旧版本标记为 superseded，保留文件供人工回溯。"""
    init_db()
    connection = _connect()
    try:
        connection.execute(
            "UPDATE documents SET status = 'superseded', updated_at = ? "
            "WHERE id = ?",
            (_now(), str(document_id)),
        )
        connection.commit()
    finally:
        connection.close()


def forget_source(source: str) -> None:
    """删除知识库文档时清理对应的导入元数据和中间文件。"""
    init_db()
    connection = _connect()
    try:
        rows = connection.execute(
            "SELECT id FROM documents WHERE source = ?", (str(source),)
        ).fetchall()
        connection.execute("DELETE FROM documents WHERE source = ?", (str(source),))
        connection.commit()
    finally:
        connection.close()

    for row in rows:
        document_id = str(row["id"])
        for folder in (
            Path(ROOT) / UPLOAD_SUBDIR / document_id,
            Path(ROOT) / DOCUMENTS_SUBDIR / document_id,
            Path(ROOT) / PROCESSING_SUBDIR / document_id,
        ):
            shutil.rmtree(folder, ignore_errors=True)


@dataclass
class StagedUpload:
    filename: str
    document_id: str
    path: Path
    digest: str
    size: int
    final: bool

    def cleanup(self) -> None:
        self.path.unlink(missing_ok=True)
        try:
            self.path.parent.rmdir()
        except OSError:
            pass


class UploadSession:
    """流式写入上传文件，边写边计算 SHA-256。

    调用方必须先调用 ``write`` 写完全部数据，再调用 ``finalize``。
    任何异常都应调用 ``abort``，避免留下可被误认为完整的文件。
    """

    def __init__(
        self,
        filename: str,
        *,
        document_id: Optional[str] = None,
        final: bool = True,
        max_bytes: int = 20 * 1024 * 1024,
    ) -> None:
        self.filename = str(filename or "未命名文件")
        self.document_id = str(document_id or uuid.uuid4().hex)
        self.final = bool(final)
        self.max_bytes = int(max_bytes)
        suffix = Path(self.filename).suffix.lower()
        self.suffix = suffix
        self._hasher = hashlib.sha256()
        self._size = 0
        self._header = b""
        self._handle: Any = None
        self._finalized = False

        if self.final:
            folder = uploads_dir(self.document_id)
        else:
            folder = Path(ROOT) / TMP_SUBDIR
            folder.mkdir(parents=True, exist_ok=True)
        name = f"source{suffix}" if self.final else f"{self.document_id}{suffix}"
        self.path = folder / name
        self.part_path = folder / f"{name}.part"

    def __enter__(self) -> "UploadSession":
        if self.max_bytes <= 0:
            raise IngestStorageError("上传大小限制不合法。", "invalid_options")
        self._handle = open(self.part_path, "wb")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        # 成功路径由 finalize 关闭文件并原子改名；只有异常时才中止。
        if exc_type is not None:
            self.abort()

    def write(self, chunk: bytes) -> None:
        if not chunk:
            return
        if self._handle is None:
            raise IngestStorageError("上传会话尚未打开。", "ingest_failed")
        self._size += len(chunk)
        if self._size > self.max_bytes:
            raise IngestStorageError(
                f"{self.filename} 超过 "
                f"{self.max_bytes // (1024 * 1024) or 1} MB 的单文件限制。",
                "too_large",
            )
        if len(self._header) < _HEADER_BYTES:
            self._header += chunk[: _HEADER_BYTES - len(self._header)]
        self._hasher.update(chunk)
        self._handle.write(chunk)

    def finalize(self) -> StagedUpload:
        if self._handle is None:
            raise IngestStorageError("上传会话尚未打开。", "ingest_failed")
        self._handle.flush()
        os.fsync(self._handle.fileno())
        self._handle.close()
        self._handle = None

        if self._size <= 0:
            self.abort()
            raise IngestStorageError(f"{self.filename} 是空文件。", "empty_file")

        magic = _MAGIC.get(self.suffix)
        if magic and not self._header.startswith(magic[0]):
            self.abort()
            raise IngestStorageError(
                f"{self.filename}：{magic[1]}", "format_mismatch"
            )

        os.replace(self.part_path, self.path)
        self._finalized = True
        return StagedUpload(
            filename=self.filename,
            document_id=self.document_id,
            path=self.path,
            digest=self._hasher.hexdigest(),
            size=self._size,
            final=self.final,
        )

    def abort(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        for path in (self.part_path, self.path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        if self.final:
            try:
                self.path.parent.rmdir()
            except OSError:
                pass


def stage_stream(
    chunks: Iterable[bytes],
    filename: str,
    *,
    document_id: Optional[str] = None,
    final: bool = True,
    max_bytes: int = 20 * 1024 * 1024,
) -> StagedUpload:
    """同步版本的上传入口，供脚本和测试使用。"""
    session = UploadSession(
        filename,
        document_id=document_id,
        final=final,
        max_bytes=max_bytes,
    )
    try:
        with session:
            for chunk in chunks:
                session.write(chunk)
        return session.finalize()
    except BaseException:
        session.abort()
        raise


DEFAULT_CHUNK_SIZE = 8 * 1024 * 1024
MIN_CHUNK_SIZE = 1 * 1024 * 1024
MAX_CHUNK_SIZE = 16 * 1024 * 1024
UPLOAD_SESSION_TTL_HOURS = 24


def _upload_session_dict(row: sqlite3.Row | None) -> Optional[Dict[str, Any]]:
    return dict(row) if row is not None else None


def create_upload_session(
    filename: str,
    total_size: int,
    *,
    relative_path: str = "",
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    max_bytes: int = 200 * 1024 * 1024,
) -> Dict[str, Any]:
    """初始化一个分片上传会话。"""
    init_db()
    name = str(filename or "未命名文件")
    total = int(total_size)
    if total <= 0:
        raise IngestStorageError(f"{name} 是空文件。", "empty_file")
    if total > int(max_bytes):
        raise IngestStorageError(
            f"{name} 超过 {int(max_bytes) // (1024 * 1024) or 1} MB 限制。",
            "too_large",
        )

    size = max(MIN_CHUNK_SIZE, min(MAX_CHUNK_SIZE, int(chunk_size)))
    total_chunks = max(1, math.ceil(total / size))
    upload_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=UPLOAD_SESSION_TTL_HOURS)
    folder = uploads_dir(upload_id)
    (folder / "parts").mkdir(parents=True, exist_ok=True)

    connection = _connect()
    try:
        connection.execute(
            "INSERT INTO upload_sessions ("
            "id, filename, relative_path, total_size, chunk_size, "
            "total_chunks, status, created_at, updated_at, expires_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                upload_id,
                name,
                str(relative_path or ""),
                total,
                size,
                total_chunks,
                "uploading",
                now.isoformat(timespec="seconds"),
                now.isoformat(timespec="seconds"),
                expires.isoformat(timespec="seconds"),
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return get_upload_session(upload_id) or {}


def get_upload_session(upload_id: str) -> Optional[Dict[str, Any]]:
    init_db()
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT * FROM upload_sessions WHERE id = ?", (str(upload_id),)
        ).fetchone()
    finally:
        connection.close()
    return _upload_session_dict(row)


def _part_path(upload_id: str, part_number: int) -> Path:
    return uploads_dir(upload_id) / "parts" / f"{part_number:06d}.part"


def _expected_part_size(session: Mapping[str, Any], part_number: int) -> int:
    index = int(part_number)
    chunk = int(session["chunk_size"])
    total = int(session["total_size"])
    if index < int(session["total_chunks"]) - 1:
        return chunk
    return total - chunk * (int(session["total_chunks"]) - 1)


def upload_progress(upload_id: str) -> Dict[str, Any]:
    session = get_upload_session(upload_id)
    if session is None:
        raise IngestStorageError("上传会话不存在。", "upload_not_found")
    connection = _connect()
    try:
        rows = connection.execute(
            "SELECT part_number, size FROM upload_parts "
            "WHERE upload_id = ? ORDER BY part_number",
            (str(upload_id),),
        ).fetchall()
    finally:
        connection.close()
    uploaded = [int(row["part_number"]) for row in rows]
    total_chunks = int(session["total_chunks"])
    uploaded_set = set(uploaded)
    missing = [n for n in range(total_chunks) if n not in uploaded_set]
    return {
        "upload_id": str(upload_id),
        "filename": session["filename"],
        "total_size": int(session["total_size"]),
        "chunk_size": int(session["chunk_size"]),
        "total_chunks": total_chunks,
        "uploaded_chunks": uploaded,
        "missing_chunks": missing,
        "uploaded_bytes": sum(int(row["size"]) for row in rows),
        "status": session["status"],
        "expires_at": session["expires_at"],
    }


def save_upload_part(
    upload_id: str,
    part_number: int,
    chunks: Iterable[bytes],
) -> Dict[str, Any]:
    """写入一个分片；重复提交同一分片是幂等的。"""
    session = get_upload_session(upload_id)
    if session is None:
        raise IngestStorageError("上传会话不存在。", "upload_not_found")
    if session["status"] != "uploading":
        raise IngestStorageError("上传会话已结束，不能继续写入分片。", "upload_closed")

    index = int(part_number)
    total_chunks = int(session["total_chunks"])
    if index < 0 or index >= total_chunks:
        raise IngestStorageError(
            f"分片编号超出范围：{index}，应在 0-{total_chunks - 1} 之间。",
            "invalid_part",
        )

    expected = _expected_part_size(session, index)
    path = _part_path(upload_id, index)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    size = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            for chunk in chunks:
                if not chunk:
                    continue
                size += len(chunk)
                if size > expected:
                    raise IngestStorageError(
                        f"分片 {index} 超过预期大小 {expected} 字节。",
                        "invalid_part",
                    )
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        if size != expected:
            raise IngestStorageError(
                f"分片 {index} 大小为 {size} 字节，预期 {expected} 字节。",
                "invalid_part",
            )
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    connection = _connect()
    try:
        connection.execute(
            "INSERT INTO upload_parts (upload_id, part_number, size, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(upload_id, part_number) DO UPDATE SET "
            "size = excluded.size, updated_at = excluded.updated_at",
            (str(upload_id), index, size, now),
        )
        connection.commit()
    finally:
        connection.close()
    return upload_progress(upload_id)


def complete_upload_session(upload_id: str) -> StagedUpload:
    """合并分片、校验完整性和文件头，返回可直接登记导入任务的文件。"""
    session = get_upload_session(upload_id)
    if session is None:
        raise IngestStorageError("上传会话不存在。", "upload_not_found")
    if session["status"] == "completed":
        return StagedUpload(
            filename=str(session["filename"]),
            document_id=str(session["document_id"] or upload_id),
            path=Path(str(session["storage_path"])),
            digest=str(session["file_hash"]),
            size=int(session["total_size"]),
            final=True,
        )
    if session["status"] != "uploading":
        raise IngestStorageError("上传会话状态不允许完成。", "upload_closed")

    total_chunks = int(session["total_chunks"])
    progress = upload_progress(upload_id)
    if progress["missing_chunks"]:
        raise IngestStorageError(
            f"还有 {len(progress['missing_chunks'])} 个分片未上传。",
            "upload_incomplete",
        )

    folder = uploads_dir(upload_id)
    suffix = Path(str(session["filename"])).suffix.lower()
    final_path = folder / f"source{suffix}"
    part_path = folder / f"source{suffix}.part"
    hasher = hashlib.sha256()
    total = 0
    header = b""

    try:
        with open(part_path, "wb") as destination:
            for index in range(total_chunks):
                source = _part_path(upload_id, index)
                expected = _expected_part_size(session, index)
                size = source.stat().st_size
                if size != expected:
                    raise IngestStorageError(
                        f"分片 {index} 大小不正确，请重新上传该分片。",
                        "invalid_part",
                    )
                with open(source, "rb") as handle:
                    while True:
                        block = handle.read(1024 * 1024)
                        if not block:
                            break
                        if len(header) < _HEADER_BYTES:
                            header += block[: _HEADER_BYTES - len(header)]
                        hasher.update(block)
                        total += len(block)
                        destination.write(block)
            destination.flush()
            os.fsync(destination.fileno())

        if total != int(session["total_size"]):
            raise IngestStorageError(
                f"合并后大小为 {total} 字节，预期 {session['total_size']} 字节。",
                "upload_incomplete",
            )
        magic = _MAGIC.get(suffix)
        if magic and not header.startswith(magic[0]):
            raise IngestStorageError(
                f"{session['filename']}：{magic[1]}", "format_mismatch"
            )
        os.replace(part_path, final_path)
    except BaseException:
        part_path.unlink(missing_ok=True)
        raise

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    connection = _connect()
    try:
        connection.execute(
            "UPDATE upload_sessions SET status = 'completed', file_hash = ?, "
            "document_id = ?, storage_path = ?, updated_at = ? WHERE id = ?",
            (
                hasher.hexdigest(),
                upload_id,
                str(final_path),
                now,
                str(upload_id),
            ),
        )
        connection.execute(
            "DELETE FROM upload_parts WHERE upload_id = ?", (str(upload_id),)
        )
        connection.commit()
    finally:
        connection.close()
    shutil.rmtree(folder / "parts", ignore_errors=True)

    return StagedUpload(
        filename=str(session["filename"]),
        document_id=upload_id,
        path=final_path,
        digest=hasher.hexdigest(),
        size=total,
        final=True,
    )


def cancel_upload_session(upload_id: str) -> None:
    session = get_upload_session(upload_id)
    if session is None:
        return
    connection = _connect()
    try:
        connection.execute(
            "DELETE FROM upload_parts WHERE upload_id = ?", (str(upload_id),)
        )
        connection.execute(
            "DELETE FROM upload_sessions WHERE id = ?", (str(upload_id),)
        )
        connection.commit()
    finally:
        connection.close()
    shutil.rmtree(Path(ROOT) / UPLOAD_SUBDIR / str(upload_id), ignore_errors=True)


def cleanup_expired_uploads() -> int:
    """清理超过 24 小时仍未完成的分片上传。"""
    init_db()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    connection = _connect()
    try:
        rows = connection.execute(
            "SELECT id FROM upload_sessions "
            "WHERE status = 'uploading' AND expires_at < ?",
            (now,),
        ).fetchall()
    finally:
        connection.close()
    for row in rows:
        cancel_upload_session(str(row["id"]))
    return len(rows)


def read_page_checkpoint(path: Path) -> Dict[int, Dict[str, Any]]:
    """读取逐页 JSONL 断点；损坏的行直接跳过，避免阻塞重试。"""
    records: Dict[int, Dict[str, Any]] = {}
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                try:
                    number = int(record.get("page_number") or 0)
                except (TypeError, ValueError):
                    continue
                if number > 0:
                    records[number] = record
    except FileNotFoundError:
        pass
    return records


def append_page_checkpoint(path: Path, record: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(dict(record), ensure_ascii=False)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(body + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def checkpoint_path(document_id: str, task_id: str) -> Path:
    return processing_dir(document_id) / f"{task_id}.pages.jsonl"


def cleanup_checkpoint(document_id: str, task_id: str) -> None:
    path = checkpoint_path(document_id, task_id)
    path.unlink(missing_ok=True)
    path.with_suffix(".json").unlink(missing_ok=True)
    try:
        path.parent.rmdir()
    except OSError:
        pass


def write_json_atomic(path: Path, payload: Mapping[str, Any] | Sequence[Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def safe_slug(filename: str) -> str:
    stem = Path(str(filename or "document")).stem
    cleaned = re.sub(r"[^\w.\-]+", "-", stem, flags=re.UNICODE)
    cleaned = cleaned.strip("._-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return cleaned[:60] or "document"


__all__ = [
    "IngestStorageError",
    "StagedUpload",
    "UploadSession",
    "append_page_checkpoint",
    "batch_statistics",
    "cancel_upload_session",
    "checkpoint_path",
    "cleanup_expired_uploads",
    "complete_upload_session",
    "claim_next_task",
    "cleanup_checkpoint",
    "configure",
    "create_task",
    "create_upload_session",
    "document_pages_dir",
    "documents_dir",
    "find_document_by_hash",
    "find_document_by_key",
    "forget_source",
    "get_document",
    "get_task",
    "get_upload_session",
    "init_db",
    "list_tasks",
    "mark_superseded",
    "processing_dir",
    "read_page_checkpoint",
    "record_document",
    "recover_tasks",
    "requeue_task",
    "root_dir",
    "safe_slug",
    "save_upload_part",
    "stage_stream",
    "update_task",
    "upload_progress",
    "uploads_dir",
    "write_json_atomic",
]
