"""MCP 服务的文件输入解析。

支持两种来源：

- ``file_id``：知识库目录或原始导入目录中的文件，相对路径或绝对路径均可；
- ``*_base64``：请求内直接携带的 Base64 数据（可带 ``data:`` URL 前缀）。

所有路径都会限制在上述两个目录内，避免 MCP 客户端读取项目中的任意文件。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Tuple

from backend.app.errors import ApiError
from src import importers as importers_module

IMAGE_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".gif",
    ".tif",
    ".tiff",
}
DOCUMENT_SUFFIXES = set(importers_module.SUPPORTED_SUFFIXES)
ALL_SUFFIXES = DOCUMENT_SUFFIXES | IMAGE_SUFFIXES

_IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"BM", ".bmp"),
    (b"II*\x00", ".tif"),
    (b"MM\x00*", ".tif"),
)


@dataclass(frozen=True)
class LoadedFile:
    """已读取并完成类型判断的输入文件。"""

    name: str
    suffix: str
    data: bytes
    kind: str
    source: str
    sha256: str

    @property
    def size(self) -> int:
        return len(self.data)


def _roots(rag_module: Any) -> list[Tuple[str, Path]]:
    roots: list[Tuple[str, Path]] = []
    for label, value in (
        ("imports", getattr(rag_module, "IMPORT_ORIGINAL_DIR", None)),
        ("ingest", getattr(rag_module, "IMPORT_INGEST_DIR", None)),
        ("kb", getattr(rag_module, "KB_DIR", None)),
    ):
        if value:
            try:
                roots.append((label, Path(value).expanduser().resolve()))
            except OSError:
                continue
    return roots


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.is_relative_to(root)
    except (AttributeError, ValueError):
        return False


def resolve_file_path(rag_module: Any, file_id: str) -> Tuple[Path, str]:
    """把 file_id 解析成允许目录内的真实路径。"""
    raw = str(file_id or "").strip()
    if not raw:
        raise ApiError(400, "file_id 不能为空。", code="invalid_request")

    roots = _roots(rag_module)
    if not roots:
        raise ApiError(
            503,
            "知识库和导入目录尚未配置，无法读取文件。",
            code="paths_not_configured",
        )

    explicit: Optional[Tuple[str, str]] = None
    for prefix, label in (
        ("imports:", "imports"),
        ("ingest:", "ingest"),
        ("kb:", "kb"),
    ):
        if raw.lower().startswith(prefix):
            explicit = (label, raw[len(prefix) :].strip())
            break

    candidates: list[Path] = []
    if explicit:
        label, relative = explicit
        root = next((path for name, path in roots if name == label), None)
        if root is None:
            raise ApiError(
                503, f"未配置 {label} 目录。", code="paths_not_configured"
            )
        candidates.append(root / relative)
    else:
        candidate_path = Path(raw).expanduser()
        if candidate_path.is_absolute():
            candidates.append(candidate_path)
        else:
            for _, root in roots:
                candidates.append(root / candidate_path)
            # 兼容直接粘贴项目内相对路径的调用方式。
            for prefix in ("storage/imports/", "storage/ingest/", "rag_data/"):
                if raw.startswith(prefix):
                    stripped = raw[len(prefix) :]
                    for _, root in roots:
                        candidates.append(root / stripped)

    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not any(_inside(resolved, root) for _, root in roots):
            continue
        if resolved.is_file():
            for name, root in roots:
                if _inside(resolved, root):
                    relative = resolved.relative_to(root).as_posix()
                    return resolved, f"{name}:{relative}"

    raise ApiError(
        404,
        f"找不到文件 {raw!r}。file_id 必须是知识库、导入清单或上传任务目录中的"
        "相对路径；也可以使用 kb:、imports: 或 ingest: 前缀。",
        code="file_not_found",
    )


def detect_suffix(name: str, data: bytes) -> str:
    """根据文件名和文件头判断后缀。"""
    suffix = Path(str(name or "")).suffix.lower()
    if suffix:
        return suffix
    if data.startswith(b"%PDF"):
        return ".pdf"
    if data.startswith(b"PK\x03\x04"):
        return ".docx"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    for magic, guessed in _IMAGE_MAGIC:
        if data.startswith(magic):
            return guessed
    return ""


def _kind_for_suffix(suffix: str) -> str:
    if suffix == ".pdf":
        return "pdf"
    if suffix == ".docx":
        return "docx"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in DOCUMENT_SUFFIXES:
        return "text"
    return "unsupported"


def decode_base64(data: str, *, max_bytes: int) -> bytes:
    raw = str(data or "").strip()
    if not raw:
        raise ApiError(400, "base64 数据不能为空。", code="invalid_request")
    if raw.startswith("data:"):
        _, _, payload = raw.partition(",")
        raw = payload
    raw = "".join(raw.split())
    try:
        decoded = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ApiError(
            400, "Base64 数据格式不正确。", code="invalid_base64"
        ) from exc
    if len(decoded) > max_bytes:
        raise ApiError(
            413,
            f"文件大小为 {len(decoded)} 字节，超过 "
            f"{max_bytes // (1024 * 1024)} MB 限制。",
            code="payload_too_large",
        )
    return decoded


def _max_file_bytes() -> int:
    return int(
        getattr(
            importers_module, "MAX_FILE_BYTES", 20 * 1024 * 1024
        )
    )


def load_file(
    rag_module: Any,
    *,
    file_id: Optional[str] = None,
    file_base64: Optional[str] = None,
    filename: Optional[str] = None,
    default_name: str = "upload.bin",
) -> LoadedFile:
    """从 file_id 或 Base64 读取一个输入文件。"""
    if bool(file_id) == bool(file_base64):
        raise ApiError(
            400,
            "file_id 和 file_base64 必须且只能提供一个。",
            code="invalid_request",
        )

    max_bytes = _max_file_bytes()
    if file_id:
        path, source = resolve_file_path(rag_module, str(file_id))
        try:
            stat = path.stat()
        except OSError as exc:
            raise ApiError(
                404, f"无法读取文件：{exc}", code="file_not_found"
            ) from exc
        if stat.st_size > max_bytes:
            raise ApiError(
                413,
                f"文件大小为 {stat.st_size} 字节，超过 "
                f"{max_bytes // (1024 * 1024)} MB 限制。",
                code="payload_too_large",
            )
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ApiError(
                400, f"无法读取文件：{exc}", code="file_unreadable"
            ) from exc
        name = str(filename or path.name)
        source_id = source
    else:
        data = decode_base64(str(file_base64), max_bytes=max_bytes)
        name = str(filename or default_name)
        source_id = f"base64:{name}"

    if not data:
        raise ApiError(400, "文件内容为空。", code="empty_file")

    suffix = detect_suffix(name, data)
    kind = _kind_for_suffix(suffix)
    if suffix not in ALL_SUFFIXES or kind == "unsupported":
        raise ApiError(
            400,
            f"不支持的文件格式：{suffix or '未知'}。"
            f"支持：{', '.join(sorted(ALL_SUFFIXES))}",
            code="unsupported_format",
        )

    return LoadedFile(
        name=name,
        suffix=suffix,
        data=data,
        kind=kind,
        source=source_id,
        sha256=hashlib.sha256(data).hexdigest(),
    )


def cap_text(text: str, limit: int) -> Tuple[str, bool]:
    """按字符数截断文本，返回 (文本, 是否截断)。"""
    value = str(text or "")
    if limit <= 0 or len(value) <= limit:
        return value, False
    return value[:limit].rstrip() + "\n\n…（内容已截断）", True
