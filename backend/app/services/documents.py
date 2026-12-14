"""知识库文档的读取、编辑和删除。

冷层是唯一的正文来源：文档目录和详情都直接扫描 ``KB_DIR``；温层只用来
补充每个文档的 Chunk 数量，因此刚导入或刚编辑、尚未重建索引的文档也能
立即出现在管理页。
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from .. import errors
from . import imports as imports_service


def parse_front_matter(text: str) -> Dict[str, Any]:
    """解析文档开头的 YAML front matter（只支持知识库使用的简单格式）。"""
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}

    meta: Dict[str, Any] = {}
    for line in lines[1:]:
        stripped = line.strip()
        if stripped in {"---", "..."}:
            break
        if ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key = key.strip().lower()
        value = value.strip().strip("'\"")
        if key == "tags":
            raw = value.strip("[]")
            meta["tags"] = [
                item.strip().strip("'\"")
                for item in raw.split(",")
                if item.strip()
            ]
        else:
            meta[key] = value
    return meta


def fallback_tags(source: str) -> List[str]:
    parts = source.split("/")[:-1]
    tags: List[str] = []
    for part in parts:
        cleaned = re.sub(r"^\d+[-_]", "", part)
        cleaned = cleaned.replace("_", "-").strip()
        if (
            cleaned
            and cleaned not in {"templates", "imports"}
            and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned)
        ):
            tags.append(cleaned)
    return tags


def excerpt(text: str, limit: int = 160) -> str:
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() in {"---", "..."}:
                lines = lines[index + 1 :]
                break

    parts: List[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ">", "|", "```", "---")):
            continue
        cleaned = re.sub(r"[*_`\[\]]", "", stripped)
        cleaned = re.sub(r"\([^)]*\)", "", cleaned).strip()
        if cleaned:
            parts.append(cleaned)
        if sum(len(part) for part in parts) >= limit:
            break

    summary = " ".join(parts)
    return summary[:limit] + ("…" if len(summary) > limit else "")


def document_entry(
    source: str,
    text: str,
    *,
    chunks: int = 0,
    lines: Optional[int] = None,
) -> Dict[str, Any]:
    """从冷层正文生成文档卡片需要的最小元数据。"""
    meta = parse_front_matter(text)
    heading = next(
        (
            line.lstrip("#").strip()
            for line in text.splitlines()
            if line.startswith("# ")
        ),
        "",
    )
    tags = meta.get("tags") or fallback_tags(source)
    if meta.get("category"):
        tags = [meta["category"], *tags]
    status = meta.get("status", "unmarked") or "unmarked"

    return {
        "source": source,
        "title": meta.get("title") or heading or Path(source).stem,
        "status": status,
        "category": meta.get("category", ""),
        "tags": list(dict.fromkeys(tags))[:6],
        "lines": int(lines if lines is not None else len(text.splitlines())),
        "chunks": chunks,
        "excerpt": excerpt(text),
    }


def document_catalog(rag_module: Any) -> Dict[str, Dict[str, Any]]:
    """以冷层文件为准生成文档目录，温层只补充 Chunk 数量。"""
    chunks_by_source: Dict[str, int] = {}
    try:
        index = rag_module.load_index()
        chunks_by_source = {
            str(item["source"]): int(item.get("chunks") or 0)
            for item in index.warm.catalog()
            if isinstance(item, dict) and item.get("source")
        }
    except (SystemExit, Exception):
        # 索引尚未建立时仍可浏览冷层文件。
        pass

    return scan_document_catalog(rag_module, chunks_by_source)


def scan_document_catalog(
    rag_module: Any,
    chunks_by_source: Optional[Dict[str, int]] = None,
) -> Dict[str, Dict[str, Any]]:
    """扫描冷层知识库目录，生成文档管理页需要的卡片元数据。"""
    kb_dir = Path(rag_module.KB_DIR)
    if not kb_dir.is_dir():
        return {}

    counts = chunks_by_source or {}
    allowed = set(getattr(rag_module, "ALLOWED_SUFFIXES", {".md"}))
    catalog: Dict[str, Dict[str, Any]] = {}
    for path in sorted(kb_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in allowed:
            continue
        relative = path.relative_to(kb_dir)
        if any(part.startswith(".") for part in relative.parts):
            continue

        source = relative.as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        catalog[source] = document_entry(
            source, text, chunks=counts.get(source, 0)
        )

    return catalog


def document_path(rag_module: Any, source: Any) -> tuple[Path, str]:
    """解析知识库内文档路径，拒绝目录穿越和不可索引的后缀。"""
    if not isinstance(source, str) or not source.strip():
        raise errors.ApiError(400, "缺少 source 参数。", code="invalid_request")

    kb_dir = Path(rag_module.KB_DIR).resolve()
    candidate = (kb_dir / source.strip()).resolve()
    if not candidate.is_relative_to(kb_dir):
        raise errors.ApiError(403, "非法的文档路径。", code="forbidden")
    if (kb_dir / source.strip()).is_symlink():
        raise errors.ApiError(
            403, "不允许操作知识库中的符号链接。", code="forbidden"
        )

    allowed = set(getattr(rag_module, "ALLOWED_SUFFIXES", {".md"}))
    if candidate.suffix.lower() not in allowed:
        raise errors.ApiError(400, "不支持的文档类型。", code="invalid_request")
    if not candidate.is_file():
        raise errors.ApiError(404, "文档不存在。", code="not_found")

    return candidate, candidate.relative_to(kb_dir).as_posix()


def document_detail(rag_module: Any, source: str) -> Dict[str, Any]:
    """读取单个知识库文件，并做目录穿越和后缀校验。"""
    candidate, relative = document_path(rag_module, source)
    text = candidate.read_text(encoding="utf-8")
    meta = parse_front_matter(text)
    heading = next(
        (
            line.lstrip("#").strip()
            for line in text.splitlines()
            if line.startswith("# ")
        ),
        "",
    )
    status = "unmarked"
    if text.lstrip("\ufeff").startswith("---"):
        status = meta.get("status", "unmarked") or "unmarked"
    tags = meta.get("tags") or fallback_tags(relative)
    if meta.get("category"):
        tags = [meta["category"], *tags]

    return {
        "source": relative,
        "title": meta.get("title") or heading or candidate.stem,
        "status": status,
        "category": meta.get("category", ""),
        "tags": list(dict.fromkeys(tags))[:6],
        "lines": len(text.splitlines()),
        "size": len(text.encode("utf-8")),
        "content": text,
    }


def require_manage_enabled(rag_module: Any) -> None:
    if not getattr(rag_module, "IMPORT_ENABLED", True):
        raise errors.ApiError(
            403,
            "知识库写入已禁用，请检查 [import] enabled 配置。",
            code="forbidden",
        )


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f"{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def backup_document(
    rag_module: Any, path: Path, relative: str, *, kind: str, move: bool
) -> Path:
    """把编辑前或删除前的文件备份到 storage/revisions 或 storage/trash。"""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination = Path(rag_module.INDEX_DIR) / kind / stamp / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if move:
        shutil.move(str(path), str(destination))
    else:
        shutil.copy2(path, destination)
    return destination


def update_document(rag_module: Any, source: Any, content: Any) -> Dict[str, Any]:
    """覆盖保存知识库文档；写入前保留一份版本备份。"""
    require_manage_enabled(rag_module)
    if not isinstance(content, str):
        raise errors.ApiError(400, "content 必须是字符串。", code="invalid_request")

    path, relative = document_path(rag_module, source)
    if not content.strip():
        raise errors.ApiError(400, "文档内容不能为空。", code="invalid_request")
    if "\x00" in content:
        raise errors.ApiError(
            400, "文档内容不能包含空字符。", code="invalid_request"
        )

    max_chars = imports_service.max_text_chars()
    if len(content) > max_chars:
        raise errors.ApiError(
            400,
            f"文档内容超过 {max_chars} 字符上限。",
            code="invalid_request",
        )
    encoded = content.encode("utf-8")
    max_bytes = imports_service.max_file_bytes()
    if len(encoded) > max_bytes:
        raise errors.ApiError(
            400,
            f"文档内容超过 {max_bytes // (1024 * 1024)} MB 上限。",
            code="invalid_request",
        )

    backup = backup_document(
        rag_module, path, relative, kind="revisions", move=False
    )
    atomic_write_text(path, content)

    document = document_detail(rag_module, relative)
    document["backup"] = _relative_backup(rag_module, backup)
    return document


def delete_document(rag_module: Any, source: Any) -> Dict[str, Any]:
    """把知识库文档移入回收目录，并清理导入溯源记录。"""
    require_manage_enabled(rag_module)
    path, relative = document_path(rag_module, source)

    backup = backup_document(rag_module, path, relative, kind="trash", move=True)
    try:
        imports_service.forget_source(relative)
    except OSError:
        # 清单清理失败不应阻止删除；重复导入时会根据文件是否存在重新判断。
        pass

    return {
        "source": relative,
        "deleted": True,
        "backup": _relative_backup(rag_module, backup),
    }


def _relative_backup(rag_module: Any, backup: Path) -> str:
    index_dir = Path(rag_module.INDEX_DIR)
    if backup.is_relative_to(index_dir):
        return backup.relative_to(index_dir).as_posix()
    return str(backup)


def body_limit(rag_module: Any) -> int:
    """编辑文档的 JSON 请求体上限，按文本和文件大小配置计算。"""
    max_chars = imports_service.max_text_chars()
    max_bytes = imports_service.max_file_bytes()
    return min(max_bytes, max_chars * 4) + 64 * 1024


def serialize_catalog(catalog: Mapping[str, Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "total": len(catalog),
        "documents": sorted(catalog.values(), key=lambda item: item["source"]),
    }
