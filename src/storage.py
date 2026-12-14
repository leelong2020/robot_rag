#!/usr/bin/env python3
"""三层数据存储中的温层实现。

整体布局：

1. 热数据层：Chroma Embedded 集合，只保存向量、``doc_id`` 和少量过滤标量；
2. 温数据层：SQLite KV，以 ``doc_id`` 为主键保存 Chunk 原文和行号/页码；
3. 冷数据层：知识库目录中的完整原始文档，以及 ``storage/imports`` 中的原件。

增量索引模式下温层是**可写**的：新版本 Chunk 先写入，manifest 原子切换
后再按 ``source + version`` 清理旧版本。旧格式（没有 ``version`` 列）
仍然可以只读打开，方便平滑升级。
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence

WARM_PREFIX = "chunks_"
WARM_SUFFIX = ".db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    doc_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '',
    ordinal INTEGER NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    page_start INTEGER,
    page_end INTEGER,
    status TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    text TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chunks_source ON chunks(source);
CREATE INDEX IF NOT EXISTS idx_chunks_source_version
    ON chunks(source, version);

CREATE TABLE IF NOT EXISTS documents (
    source TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '',
    lines INTEGER NOT NULL,
    chunks INTEGER NOT NULL,
    PRIMARY KEY (source, version)
);
"""


@contextmanager
def _open_readonly(path: Path) -> Iterator[sqlite3.Connection]:
    if not path.is_file():
        raise FileNotFoundError(f"温层数据文件不存在：{path}")
    connection = sqlite3.connect(
        f"file:{path.as_posix()}?mode=ro",
        uri=True,
        timeout=5.0,
        check_same_thread=False,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    connection.execute("PRAGMA cache_size = -16384")
    try:
        yield connection
    finally:
        connection.close()


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    try:
        rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.DatabaseError:
        return set()
    return {str(row[1]) for row in rows}


def _ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA)
    columns = _table_columns(connection, "chunks")
    if "version" not in columns:
        connection.execute(
            "ALTER TABLE chunks ADD COLUMN version TEXT NOT NULL DEFAULT ''"
        )
    doc_columns = _table_columns(connection, "documents")
    if "version" not in doc_columns:
        connection.execute(
            "ALTER TABLE documents ADD COLUMN version TEXT NOT NULL DEFAULT ''"
        )


class WarmStore:
    """温层访问器：按 ``doc_id`` 回查 Chunk 原文。"""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        try:
            with _open_readonly(self.path) as connection:
                self.has_version = "version" in _table_columns(
                    connection, "chunks"
                )
        except (OSError, sqlite3.DatabaseError):
            self.has_version = False

    def count(self) -> int:
        with _open_readonly(self.path) as connection:
            row = connection.execute("SELECT COUNT(*) FROM chunks").fetchone()
        return int(row[0]) if row else 0

    def fetch(self, doc_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        """批量回查 Chunk；返回 ``doc_id -> 记录`` 的映射。"""
        ids = [str(doc_id) for doc_id in doc_ids]
        if not ids:
            return {}

        version_column = "version" if self.has_version else "'' AS version"
        result: Dict[str, Dict[str, Any]] = {}
        with _open_readonly(self.path) as connection:
            # SQLite 的变量数量有上限，按 500 个一批查询。
            for start in range(0, len(ids), 500):
                batch = ids[start : start + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = connection.execute(
                    "SELECT doc_id, source, "
                    f"{version_column}, start_line, end_line, "
                    "page_start, page_end, status, text "
                    f"FROM chunks WHERE doc_id IN ({placeholders})",
                    batch,
                ).fetchall()
                for row in rows:
                    result[str(row["doc_id"])] = {
                        "source": str(row["source"]),
                        "version": str(row["version"] or ""),
                        "start_line": int(row["start_line"]),
                        "end_line": int(row["end_line"]),
                        "page_start": row["page_start"],
                        "page_end": row["page_end"],
                        "status": str(row["status"] or "unmarked"),
                        "text": str(row["text"]),
                    }
        return result

    def catalog(self) -> List[Dict[str, Any]]:
        """返回文档目录摘要；完整原文仍从冷层读取。"""
        with _open_readonly(self.path) as connection:
            rows = connection.execute(
                "SELECT source, MAX(lines) AS lines, MAX(chunks) AS chunks "
                "FROM documents GROUP BY source ORDER BY source"
            ).fetchall()
        return [
            {
                "source": str(row["source"]),
                "lines": int(row["lines"]),
                "chunks": int(row["chunks"]),
            }
            for row in rows
        ]

    def has_source(self, source: str) -> bool:
        with _open_readonly(self.path) as connection:
            row = connection.execute(
                "SELECT 1 FROM chunks WHERE source = ? LIMIT 1", (source,)
            ).fetchone()
        return row is not None


def create_warm_store(
    path: Path | str,
    chunks: Iterable[Mapping[str, Any]],
) -> Path:
    """构建新的温层数据库；写入完成后原子替换目标文件。

    ``chunks`` 中每个元素至少需要包含：
    ``doc_id``、``source``、``ordinal``、``start_line``、``end_line``、
    ``status``、``text``。页码、版本和分类可以为空。
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        connection = sqlite3.connect(str(tmp_path))
        try:
            _ensure_schema(connection)
            connection.executemany(
                "INSERT INTO chunks ("
                "doc_id, source, version, ordinal, start_line, end_line, "
                "page_start, page_end, status, category, created_at, text"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        str(item["doc_id"]),
                        str(item["source"]),
                        str(item.get("version") or ""),
                        int(item["ordinal"]),
                        int(item["start_line"]),
                        int(item["end_line"]),
                        item.get("page_start"),
                        item.get("page_end"),
                        str(item.get("status") or "unmarked"),
                        str(item.get("category") or ""),
                        str(item.get("created_at") or ""),
                        str(item["text"]),
                    )
                    for item in chunks
                ],
            )
            connection.execute(
                "INSERT INTO documents (source, version, lines, chunks) "
                "SELECT source, version, MAX(end_line), COUNT(*) "
                "FROM chunks GROUP BY source, version"
            )
            connection.commit()
            connection.execute("PRAGMA optimize")
        finally:
            connection.close()

        os.replace(tmp_path, destination)
    except BaseException:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise

    return destination


def upsert_warm_chunks(
    path: Path | str,
    chunks: Sequence[Mapping[str, Any]],
) -> None:
    """增量写入新版本 Chunk，并更新对应 source/version 的目录行。"""
    if not chunks:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(target), timeout=15.0)
    try:
        _ensure_schema(connection)
        connection.execute("BEGIN IMMEDIATE")
        connection.executemany(
            "INSERT OR REPLACE INTO chunks ("
            "doc_id, source, version, ordinal, start_line, end_line, "
            "page_start, page_end, status, category, created_at, text"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    str(item["doc_id"]),
                    str(item["source"]),
                    str(item.get("version") or ""),
                    int(item["ordinal"]),
                    int(item["start_line"]),
                    int(item["end_line"]),
                    item.get("page_start"),
                    item.get("page_end"),
                    str(item.get("status") or "unmarked"),
                    str(item.get("category") or ""),
                    str(item.get("created_at") or ""),
                    str(item["text"]),
                )
                for item in chunks
            ],
        )
        pairs = {
            (str(item["source"]), str(item.get("version") or ""))
            for item in chunks
        }
        for source, version in pairs:
            connection.execute(
                "DELETE FROM documents WHERE source = ? AND version = ?",
                (source, version),
            )
            connection.execute(
                "INSERT INTO documents (source, version, lines, chunks) "
                "SELECT source, version, MAX(end_line), COUNT(*) FROM chunks "
                "WHERE source = ? AND version = ? GROUP BY source, version",
                (source, version),
            )
        connection.commit()
        connection.execute("PRAGMA optimize")
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def delete_warm_versions(
    path: Path | str,
    source: str,
    keep_version: Optional[str] = None,
    *,
    delete_source: bool = False,
) -> None:
    """删除一个 source 的旧版本；keep_version 为 None 时删除整个 source。"""
    target = Path(path)
    if not target.is_file():
        return
    connection = sqlite3.connect(str(target), timeout=15.0)
    try:
        _ensure_schema(connection)
        connection.execute("BEGIN IMMEDIATE")
        if delete_source or keep_version is None:
            connection.execute("DELETE FROM chunks WHERE source = ?", (source,))
            connection.execute("DELETE FROM documents WHERE source = ?", (source,))
        else:
            connection.execute(
                "DELETE FROM chunks WHERE source = ? AND version <> ?",
                (source, str(keep_version)),
            )
            connection.execute(
                "DELETE FROM documents WHERE source = ? AND version <> ?",
                (source, str(keep_version)),
            )
        connection.commit()
        connection.execute("PRAGMA optimize")
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def cleanup_warm_stores(directory: Path | str, keep: Optional[str]) -> None:
    """删除历史温层文件；当前 manifest 指向的文件始终保留。"""
    folder = Path(directory)
    if not folder.is_dir():
        return
    for path in folder.glob(f"{WARM_PREFIX}*{WARM_SUFFIX}"):
        if keep and path.name == keep:
            continue
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    for path in folder.glob(f".{WARM_PREFIX}*{WARM_SUFFIX}.*"):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


__all__ = [
    "WARM_PREFIX",
    "WARM_SUFFIX",
    "WarmStore",
    "cleanup_warm_stores",
    "create_warm_store",
    "delete_warm_versions",
    "upsert_warm_chunks",
]
