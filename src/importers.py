#!/usr/bin/env python3
"""知识库文档导入：把常见文档格式转换成可索引的 Markdown。

支持：
  - 纯文本：txt / md / csv / log / py / service；
  - Word：docx（python-docx，保留标题、列表和表格）；
  - PDF：pypdf（按页提取文本，扫描版会拒绝并提示先做 OCR）。

旧版 .doc 是二进制格式，P0 不解析，由调用方提示用户另存为 .docx。

转换后的 Markdown 会写入 ``KB_DIR/imports/YYYY-MM-DD/``，原始文件备份到
``ORIGINAL_DIR``，并维护 ``imports.json`` 清单用于去重和溯源。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
)

try:  # 兼容包导入和直接执行。
    from . import ocr as ocr_module
except ImportError:  # pragma: no cover
    import ocr as ocr_module

PROJECT_ROOT = Path(__file__).resolve().parent.parent

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".log", ".py", ".service"}
DOCX_SUFFIXES = {".docx"}
PDF_SUFFIXES = {".pdf"}
LEGACY_DOC_SUFFIXES = {".doc"}
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | DOCX_SUFFIXES | PDF_SUFFIXES

DOC_STATUSES = {"unmarked", "draft", "verified"}
PREVIEW_CHARS = 6000

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_PDF_BYTES = 200 * 1024 * 1024
MAX_FILES_PER_BATCH = 10
MAX_BATCH_BYTES = 500 * 1024 * 1024
MAX_PDF_PAGES = 500
MAX_TEXT_CHARS = 2_000_000
MAX_TAGS = 8
MAX_TAG_CHARS = 24
MAX_CATEGORY_CHARS = 40
MAX_DOCX_ENTRIES = 5000
MAX_DOCX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024

AUTO_REINDEX = True
DEFAULT_STATUS = "unmarked"
ENABLED = True
ORIGINAL_DIR = PROJECT_ROOT / "storage" / "imports"
KB_DIR = PROJECT_ROOT / "rag_data" / "robot-ops-kb"

_MANIFEST_LOCK = threading.Lock()
_MANIFEST_NAME = "imports.json"
_HEADER_BYTES = 8
_ORIGINAL_MAGIC = {
    ".pdf": (b"%PDF", "PDF 文件头不匹配，请确认文件没有损坏。"),
    ".docx": (b"PK\x03\x04", "DOCX 文件头不匹配，请确认文件没有损坏。"),
}


class IngestError(ValueError):
    """可预期的导入失败，携带给前端展示的错误码。"""

    def __init__(self, message: str, code: str = "invalid_document") -> None:
        super().__init__(message)
        self.code = code


def configure(
    *,
    enabled: bool | None = None,
    kb_dir: Path | str | None = None,
    original_dir: Path | str | None = None,
    max_file_bytes: int | None = None,
    max_pdf_bytes: int | None = None,
    max_files_per_batch: int | None = None,
    max_batch_bytes: int | None = None,
    max_pdf_pages: int | None = None,
    max_text_chars: int | None = None,
    auto_reindex: bool | None = None,
    default_status: str | None = None,
) -> None:
    """由 Web 入口在启动时注入配置；未传的项保持默认值。"""
    global KB_DIR, ORIGINAL_DIR, MAX_FILE_BYTES, MAX_PDF_BYTES
    global MAX_FILES_PER_BATCH
    global MAX_BATCH_BYTES, MAX_PDF_PAGES, MAX_TEXT_CHARS, AUTO_REINDEX
    global DEFAULT_STATUS, ENABLED

    if enabled is not None:
        ENABLED = bool(enabled)
    if kb_dir is not None:
        KB_DIR = Path(kb_dir)
    if original_dir is not None:
        ORIGINAL_DIR = Path(original_dir)
    if max_file_bytes is not None:
        MAX_FILE_BYTES = int(max_file_bytes)
    if max_pdf_bytes is not None:
        MAX_PDF_BYTES = int(max_pdf_bytes)
    if max_files_per_batch is not None:
        MAX_FILES_PER_BATCH = int(max_files_per_batch)
    if max_batch_bytes is not None:
        MAX_BATCH_BYTES = int(max_batch_bytes)
    if max_pdf_pages is not None:
        MAX_PDF_PAGES = int(max_pdf_pages)
    if max_text_chars is not None:
        MAX_TEXT_CHARS = int(max_text_chars)
    if auto_reindex is not None:
        AUTO_REINDEX = bool(auto_reindex)
    if default_status is not None:
        DEFAULT_STATUS = str(default_status)


def get_capabilities() -> Dict[str, Any]:
    """返回前端展示用的格式与限制信息。"""
    formats = [
        {"extension": ".pdf", "label": "PDF", "kind": "document", "available": True},
        {"extension": ".docx", "label": "Word (docx)", "kind": "document", "available": True},
        {"extension": ".txt", "label": "纯文本", "kind": "text", "available": True},
        {"extension": ".md", "label": "Markdown", "kind": "text", "available": True},
        {"extension": ".csv", "label": "CSV", "kind": "text", "available": True},
        {"extension": ".log", "label": "日志", "kind": "text", "available": True},
        {"extension": ".py", "label": "Python", "kind": "text", "available": True},
        {"extension": ".service", "label": "systemd service", "kind": "text", "available": True},
        {
            "extension": ".doc",
            "label": "Word 97-2003 (doc)",
            "kind": "document",
            "available": False,
            "hint": "旧版 .doc 暂不支持，请用 Word/LibreOffice 另存为 .docx 后导入。",
        },
    ]
    return {
        "enabled": ENABLED,
        "formats": formats,
        "supported_extensions": sorted(SUPPORTED_SUFFIXES),
        "limits": {
            "max_file_bytes": MAX_FILE_BYTES,
            "max_pdf_bytes": MAX_PDF_BYTES,
            "max_files_per_batch": MAX_FILES_PER_BATCH,
            "max_batch_bytes": MAX_BATCH_BYTES,
            "max_pdf_pages": MAX_PDF_PAGES,
            "max_text_chars": MAX_TEXT_CHARS,
        },
        "auto_reindex": AUTO_REINDEX,
        "default_status": DEFAULT_STATUS,
        "statuses": sorted(DOC_STATUSES),
        "ocr": ocr_module.get_capabilities(),
    }


def parse_tags(raw: Any) -> List[str]:
    """把逗号/空白分隔的标签字符串转成去重后的列表。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        candidates = re.split(r"[,，;；\s]+", raw)
    elif isinstance(raw, Iterable):
        candidates = [str(item) for item in raw]
    else:
        candidates = [str(raw)]

    tags: List[str] = []
    for item in candidates:
        cleaned = re.sub(r"[\[\]\"'`]", "", item).strip()
        cleaned = cleaned[:MAX_TAG_CHARS]
        if cleaned and cleaned not in tags:
            tags.append(cleaned)
        if len(tags) >= MAX_TAGS:
            break
    return tags


def validate_filename(filename: str) -> str:
    """在上传前校验扩展名，避免把整个文件写入磁盘后才发现不支持。"""
    original = _display_name(filename)
    suffix = Path(original).suffix.lower()
    if suffix in LEGACY_DOC_SUFFIXES:
        raise IngestError(
            "旧版 .doc 暂不支持，请用 Word 或 LibreOffice 另存为 .docx 后导入。",
            "unsupported_format",
        )
    if suffix not in SUPPORTED_SUFFIXES:
        raise IngestError(
            f"不支持的文件格式：{suffix or '未知'}。"
            "支持 PDF、DOCX、TXT、Markdown、CSV、日志和文本配置。",
            "unsupported_format",
        )
    return original


def size_limit_for(filename: str) -> int:
    """PDF 使用独立的大小上限，其余格式沿用通用上限。"""
    suffix = Path(_display_name(filename)).suffix.lower()
    return MAX_PDF_BYTES if suffix in PDF_SUFFIXES else MAX_FILE_BYTES


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _display_name(filename: str) -> str:
    """只保留文件名部分，去掉路径和控制字符。"""
    name = unicodedata.normalize("NFKC", str(filename or ""))
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]+", "", name).strip().strip(".")
    return name[:160] or "document"


def _safe_slug(filename: str) -> str:
    stem = Path(_display_name(filename)).stem
    cleaned = re.sub(r"[^\w.\-]+", "-", stem, flags=re.UNICODE)
    cleaned = cleaned.strip("._-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return (cleaned[:60] or "document")


def _safe_original_name(filename: str) -> str:
    name = _display_name(filename)
    name = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "_", name, flags=re.UNICODE)
    name = name.strip("._-") or "document"
    if len(name) <= 120:
        return name
    suffix = Path(name).suffix[:16]
    return name[: 120 - len(suffix)] + suffix


def _yaml_string(value: str) -> str:
    # JSON 字符串同时也是合法的 YAML 双引号字符串。
    return json.dumps(value, ensure_ascii=False)


def _decode_text(data: bytes, source: str) -> tuple[str, List[str]]:
    warnings: List[str] = []
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16"), warnings
        except UnicodeDecodeError as exc:
            raise IngestError(
                f"{source} 不是有效的 UTF-16 文本：{exc}", "decode_failed"
            ) from exc

    if b"\x00" in data[:4096]:
        raise IngestError(
            f"{source} 看起来是二进制文件，无法按文本导入。", "decode_failed"
        )

    for encoding, label in (("utf-8-sig", "UTF-8"), ("gb18030", "GB18030")):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if encoding == "gb18030":
            warnings.append("文件不是 UTF-8 编码，已按 GB18030 解码。")
        return text, warnings

    raise IngestError(
        f"{source} 既不是 UTF-8 也不是 GB18030 文本，请转成 UTF-8 后重试。",
        "decode_failed",
    )


def _clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\x0c", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0e-\x1f\x7f]", "", text)
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _truncate(text: str, warnings: List[str]) -> str:
    if len(text) <= MAX_TEXT_CHARS:
        return text
    warnings.append(
        f"文本超过 {MAX_TEXT_CHARS} 字符，已截断；完整内容请查看原始文件。"
    )
    return text[:MAX_TEXT_CHARS].rstrip()


def _strip_front_matter(text: str) -> tuple[str, bool]:
    """移除 Markdown 文件自带的 front matter。"""
    if not text.startswith("---"):
        return text, False
    lines = text.splitlines()
    for index in range(1, len(lines)):
        if lines[index].strip() in {"---", "..."}:
            return "\n".join(lines[index + 1 :]).lstrip("\n"), True
    return text, False


def _extract_text_file(data: bytes, name: str) -> tuple[str, Dict[str, Any], List[str]]:
    text, warnings = _decode_text(data, name)
    text = _clean_text(text)
    suffix = Path(name).suffix.lower()
    if suffix in {".md", ".markdown"}:
        text, had_front_matter = _strip_front_matter(text)
        if had_front_matter:
            warnings.append(
                "已忽略原 Markdown 的 front matter，"
                "标题、状态和标签以本次导入设置为准。"
            )
    if not text:
        raise IngestError(f"{name} 中没有可导入的文本。", "empty_text")
    text = _truncate(text, warnings)
    return text, {"extractor": "text"}, warnings


def _docx_heading_level(style_name: str) -> Optional[int]:
    match = re.search(r"(?:heading|标题)\s*([1-6])", style_name or "", re.I)
    return int(match.group(1)) if match else None


def _docx_table_markdown(table: Any) -> str:
    rows: List[List[str]] = []
    for row in table.rows:
        cells = []
        for cell in row.cells:
            value = " ".join(
                paragraph.text.strip()
                for paragraph in cell.paragraphs
                if paragraph.text.strip()
            )
            cells.append(value.replace("|", "\\|"))
        if any(cells):
            rows.append(cells)

    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    header = rows[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in rows[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _extract_docx(data: bytes, name: str) -> tuple[str, Dict[str, Any], List[str]]:
    warnings: List[str] = []
    try:
        import zipfile

        from docx import Document
        from docx.oxml.ns import qn
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:  # pragma: no cover - 依赖缺失时给出明确提示
        raise IngestError(
            "缺少 python-docx，无法解析 .docx。请先安装依赖。",
            "missing_dependency",
        ) from exc

    # docx 本质是 zip，先限制条目数和解压后总大小，避免解压炸弹。
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_DOCX_ENTRIES:
                raise IngestError(
                    f"{name} 内部文件数量异常，已拒绝解析。",
                    "docx_invalid",
                )
            total_size = sum(info.file_size for info in infos)
            if total_size > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise IngestError(
                    f"{name} 解压后体积超过 "
                    f"{MAX_DOCX_UNCOMPRESSED_BYTES // (1024 * 1024)} MB，"
                    "已拒绝解析。",
                    "docx_invalid",
                )
    except IngestError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise IngestError(
            f"{name} 不是有效的 .docx 文件：{exc}", "docx_invalid"
        ) from exc

    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:
        raise IngestError(
            f"{name} 不是有效的 .docx 文件：{exc}", "docx_invalid"
        ) from exc

    blocks: List[str] = []
    heading_title = ""
    for child in document.element.body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if not text:
                continue
            try:
                style = paragraph.style.name if paragraph.style else ""
            except Exception:
                style = ""
            level = _docx_heading_level(style)
            if level:
                if not heading_title:
                    heading_title = text
                blocks.append("#" * level + " " + text)
            elif style.lower().startswith(("list", "列表")):
                blocks.append("- " + text)
            else:
                blocks.append(text)
        elif child.tag == qn("w:tbl"):
            table = Table(child, document)
            rendered = _docx_table_markdown(table)
            if rendered:
                blocks.append(rendered)

    if getattr(document, "inline_shapes", None):
        warnings.append("文档中的图片未导入，仅保留了文字和表格。")

    text = "\n\n".join(blocks)
    if not text.strip():
        raise IngestError(
            f"{name} 中没有可提取的文字（可能只有图片或表格为空）。",
            "empty_text",
        )

    text = _truncate(text, warnings)
    return text, {"extractor": "python-docx", "title": heading_title}, warnings


def _text_page_records(page_texts: Sequence[str]) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for number, text in enumerate(page_texts, start=1):
        cleaned = (text or "").strip()
        records.append(
            {
                "page_number": number,
                "method": "text",
                "model": "",
                "engine": "text",
                "text": cleaned,
                "status": "succeeded" if cleaned else "empty",
                "elapsed_ms": 0,
                "error": "",
                "alternatives": [],
            }
        )
    return records


def _page_sections(records: Sequence[Mapping[str, Any]], *, include_markers: bool) -> str:
    sections: List[str] = []
    for record in records:
        number = int(record["page_number"])
        text = str(record.get("text") or "").strip()
        if include_markers:
            sections.append(f"<!-- 第 {number} 页 -->\n{text}".strip())
        elif text:
            sections.append(text)
    return "\n\n".join(sections).strip()


def _extract_pdf(
    source: bytes | str | Path,
    name: str,
    *,
    ocr_mode: str = "off",
    ocr_pages: Optional[Any] = None,
    allow_no_text: bool = False,
    resume_records: Optional[Mapping[int, Mapping[str, Any]]] = None,
    on_page: Optional[Callable[[Mapping[str, Any]], None]] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
) -> tuple[str, Dict[str, Any], List[str]]:
    warnings: List[str] = []
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as exc:  # pragma: no cover
        raise IngestError(
            "缺少 pypdf，无法解析 .pdf。请先安装依赖。",
            "missing_dependency",
        ) from exc

    try:
        # 传入路径时 pypdf 会按需读取页面，不会把整个 PDF 复制进内存。
        if isinstance(source, (str, Path)):
            reader = PdfReader(str(source))
        else:
            reader = PdfReader(io.BytesIO(source))
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception:
                unlocked = 0
            if not unlocked:
                raise IngestError(
                    f"{name} 是加密 PDF，请先解除密码后再导入。",
                    "pdf_encrypted",
                )

        pages = len(reader.pages)
        if pages == 0:
            raise IngestError(f"{name} 中没有页面。", "pdf_invalid")
        if pages > MAX_PDF_PAGES:
            raise IngestError(
                f"{name} 共 {pages} 页，超过单文件 {MAX_PDF_PAGES} 页的限制。",
                "too_many_pages",
            )

        page_texts: List[str] = []
        for number, page in enumerate(reader.pages, start=1):
            try:
                raw = page.extract_text() or ""
            except Exception:
                raw = ""
            page_texts.append(_clean_text(raw))
            if on_progress is not None and (
                number == pages or number % 10 == 0
            ):
                on_progress(number, pages, "extracting")

        metadata = reader.metadata
        raw_title = (
            str(metadata.title).strip()
            if metadata is not None and getattr(metadata, "title", None)
            else ""
        )
    except IngestError:
        raise
    except (PdfReadError, ValueError, OSError, KeyError) as exc:
        raise IngestError(
            f"{name} 不是有效的 PDF 文件：{exc}", "pdf_invalid"
        ) from exc
    except Exception as exc:
        raise IngestError(
            f"{name} 解析失败：{exc}", "pdf_invalid"
        ) from exc

    text_chars = sum(len(item.strip()) for item in page_texts)
    selected_mode = (ocr_mode or "off").strip().lower()
    if selected_mode not in ocr_module.DEFAULT_MODES:
        raise IngestError(
            f"未知 OCR 模式：{selected_mode}。可选值："
            + "、".join(ocr_module.DEFAULT_MODES),
            "invalid_options",
        )

    ocr_used = False
    if selected_mode != "off":
        try:
            records = ocr_module.process_pdf(
                source,
                page_texts,
                mode=selected_mode,
                pages=ocr_pages,
                existing=resume_records,
                on_page=on_page,
                on_progress=on_progress,
            )
        except ocr_module.OcrError as exc:
            raise IngestError(str(exc), exc.code) from exc
        ocr_used = any(
            record.get("method") in {"ocr", "compare"} for record in records
        )
    else:
        records = _text_page_records(page_texts)
        if on_page is not None:
            for record in records:
                on_page(record)
        if on_progress is not None:
            on_progress(pages, pages, "processing")

    include_markers = pages > 1 or selected_mode != "off"
    body = _page_sections(records, include_markers=include_markers)
    total_chars = sum(len(str(record.get("text") or "").strip()) for record in records)

    if total_chars < 10:
        if allow_no_text:
            warnings.append(
                "扫描版 PDF：预览阶段没有可提取的文字，"
                "将在导入时按所选 OCR 模式处理。"
            )
        elif selected_mode == "off":
            raise IngestError(
                f"{name} 没有提取到文字，可能是扫描版 PDF。"
                "可在导入时选择 OCR 模式，或先做 OCR 后再导入。",
                "pdf_no_text",
            )
        else:
            raise IngestError(
                f"{name} 经 OCR 后仍没有提取到文字。请检查 PDF 页面是否清晰，"
                "或换用另一个 OCR 引擎后再试。",
                "pdf_no_text",
            )

    failed_pages = [
        record
        for record in records
        if record.get("status") in {"failed", "partial"}
    ]
    if failed_pages:
        first_error = next(
            (str(item.get("error")) for item in failed_pages if item.get("error")),
            "",
        )
        warnings.append(
            f"有 {len(failed_pages)} 页 OCR 未完全成功"
            + (f"：{first_error}" if first_error else "。")
        )

    if ocr_used:
        warnings.append(
            "OCR 文本可能包含识别错误，请重点核对数字、型号、单位、"
            "寄存器地址和表格。"
        )
        compare_records = [
            record for record in records if record.get("method") == "compare"
        ]
        differences = [
            record
            for record in compare_records
            if (record.get("comparison") or {}).get("identical") is False
        ]
        if differences:
            warnings.append(
                f"双 OCR 有 {len(differences)} 页输出不一致，需要人工核对；"
                "不一致不代表任一引擎错误。"
            )
    elif text_chars / pages < 20 and not allow_no_text:
        warnings.append(
            "PDF 每页可提取文字很少，可能是扫描版或图表为主，请核对导入结果。"
        )

    body = _truncate(body, warnings)
    title = raw_title
    extractor = "pypdf+ocr" if selected_mode != "off" else "pypdf"
    ocr_summary = _summarize_ocr(records, selected_mode)
    return (
        body,
        {
            "extractor": extractor,
            "pages": pages,
            "title": title,
            "page_records": records,
            "ocr_summary": ocr_summary,
            "ocr_pending": allow_no_text and total_chars < 10,
        },
        warnings,
    )


def _summarize_ocr(
    records: Sequence[Mapping[str, Any]], mode: str
) -> Dict[str, Any]:
    ocr_records = [
        record for record in records if record.get("method") in {"ocr", "compare"}
    ]
    failed = [
        record
        for record in ocr_records
        if record.get("status") in {"failed", "partial"}
    ]
    comparison_pages = [
        record for record in records if record.get("method") == "compare"
    ]
    differing = [
        record
        for record in comparison_pages
        if (record.get("comparison") or {}).get("identical") is False
    ]
    preview: List[Dict[str, Any]] = []
    for record in comparison_pages[:5]:
        alternative = (record.get("alternatives") or [{}])[0]
        primary_text = str(record.get("text") or "")
        secondary_text = str(alternative.get("text") or "")
        preview.append(
            {
                "page_number": record.get("page_number"),
                "status": record.get("status"),
                "primary_model": record.get("model"),
                "secondary_model": alternative.get("model"),
                "primary_elapsed_ms": record.get("elapsed_ms"),
                "secondary_elapsed_ms": alternative.get("elapsed_ms"),
                "primary_text": primary_text[:1200],
                "secondary_text": secondary_text[:1200],
                "truncated": len(primary_text) > 1200
                or len(secondary_text) > 1200,
                "identical": (record.get("comparison") or {}).get("identical"),
                "error": record.get("error") or alternative.get("error") or "",
            }
        )
    return {
        "mode": mode,
        "page_count": len(records),
        "ocr_pages": len(ocr_records),
        "failed_pages": len(failed),
        "compare_pages": len(comparison_pages),
        "differences": len(differing),
        "comparisons": preview,
    }


def _build_markdown(
    *,
    title: str,
    body: str,
    original_name: str,
    source_format: str,
    status: str,
    tags: Sequence[str],
    category: str,
    digest: str,
    extractor: str,
    pages: Optional[int],
) -> str:
    lines = [
        "---",
        f"title: {_yaml_string(title)}",
        f"status: {status}",
        f"source_format: {source_format.lstrip('.')}",
        f"original_name: {_yaml_string(original_name)}",
        f"imported_at: {_yaml_string(_utc_now())}",
        f"content_sha256: {digest}",
        f"extractor: {extractor}",
    ]
    if pages:
        lines.append(f"pages: {pages}")
    if tags:
        inner = ", ".join(_yaml_string(tag) for tag in tags)
        lines.append(f"tags: [{inner}]")
    if category:
        lines.append(f"category: {_yaml_string(category)}")
    lines.extend(["---", ""])
    # 正文自带一级标题时不再重复插入，避免出现两个同名 H1。
    if not body.lstrip().startswith("# "):
        lines.extend([f"# {title}", ""])
    lines.extend([body, ""])
    return "\n".join(lines)


def _prepare(
    *,
    original: str,
    suffix: str,
    source: bytes | str | Path,
    data: Optional[bytes],
    size: int,
    digest: str,
    status: Optional[str],
    tags: Any,
    category: str,
    title: Optional[str],
    ocr_mode: Optional[str],
    ocr_pages: Optional[Any],
    allow_no_text: bool,
    resume_records: Optional[Mapping[int, Mapping[str, Any]]],
    on_page: Optional[Callable[[Mapping[str, Any]], None]],
    on_progress: Optional[Callable[[int, int, str], None]],
) -> Dict[str, Any]:
    limit = size_limit_for(original)
    if size <= 0:
        raise IngestError(f"{original} 是空文件。", "empty_file")
    if size > limit:
        raise IngestError(
            f"{original} 大小为 {size} 字节，超过 "
            f"{limit // (1024 * 1024) or 1} MB 的单文件限制。",
            "too_large",
        )

    magic = _ORIGINAL_MAGIC.get(suffix)
    if magic:
        header = data[:_HEADER_BYTES] if data is not None else _read_header(source)
        if not header.startswith(magic[0]):
            raise IngestError(f"{original}：{magic[1]}", "format_mismatch")

    if suffix in PDF_SUFFIXES:
        body, meta, warnings = _extract_pdf(
            source,
            original,
            ocr_mode=ocr_mode or "off",
            ocr_pages=ocr_pages,
            allow_no_text=allow_no_text,
            resume_records=resume_records,
            on_page=on_page,
            on_progress=on_progress,
        )
    elif suffix in DOCX_SUFFIXES:
        if data is None:
            data = Path(source).read_bytes()
        body, meta, warnings = _extract_docx(data, original)
    else:
        if data is None:
            data = Path(source).read_bytes()
        body, meta, warnings = _extract_text_file(data, original)

    chosen_status = (status or DEFAULT_STATUS).strip().lower()
    if chosen_status not in DOC_STATUSES:
        raise IngestError(
            f"文档状态不合法：{chosen_status}。"
            f"可选值：{'、'.join(sorted(DOC_STATUSES))}。",
            "invalid_options",
        )

    chosen_tags = parse_tags(tags)
    chosen_category = re.sub(r"\s+", " ", str(category or "")).strip()
    chosen_category = chosen_category[:MAX_CATEGORY_CHARS]

    if title is not None and str(title).strip():
        chosen_title = re.sub(r"\s+", " ", str(title)).strip()[:120]
    else:
        chosen_title = (meta.get("title") or Path(original).stem).strip()
        chosen_title = re.sub(r"[\r\n]+", " ", chosen_title)[:120] or "未命名文档"

    markdown = _build_markdown(
        title=chosen_title,
        body=body,
        original_name=original,
        source_format=suffix,
        status=chosen_status,
        tags=chosen_tags,
        category=chosen_category,
        digest=digest,
        extractor=str(meta.get("extractor") or "unknown"),
        pages=meta.get("pages"),
    )

    return {
        "original": original,
        "format": suffix,
        "title": chosen_title,
        "status": chosen_status,
        "tags": chosen_tags,
        "category": chosen_category,
        "chars": len(body),
        "pages": meta.get("pages"),
        "warnings": warnings,
        "markdown": markdown,
        "preview": markdown[:PREVIEW_CHARS],
        "preview_truncated": len(markdown) > PREVIEW_CHARS,
        "sha256": digest,
        "size": size,
        "page_records": meta.get("page_records") or [],
        "ocr": meta.get("ocr_summary") or {},
        "ocr_pending": bool(meta.get("ocr_pending")),
    }


def _read_header(source: bytes | str | Path) -> bytes:
    if isinstance(source, (str, Path)):
        with open(source, "rb") as handle:
            return handle.read(_HEADER_BYTES)
    return source[:_HEADER_BYTES]


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def prepare_import(
    filename: str,
    data: bytes,
    *,
    status: Optional[str] = None,
    tags: Any = None,
    category: str = "",
    title: Optional[str] = None,
    ocr_mode: Optional[str] = None,
    ocr_pages: Optional[Any] = None,
    allow_no_text: bool = False,
    resume_records: Optional[Mapping[int, Mapping[str, Any]]] = None,
    on_page: Optional[Callable[[Mapping[str, Any]], None]] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """解析内存中的文件并生成待写入的 Markdown，不落盘。"""
    original = validate_filename(filename)
    suffix = Path(original).suffix.lower()
    return _prepare(
        original=original,
        suffix=suffix,
        source=data,
        data=data,
        size=len(data),
        digest=hashlib.sha256(data).hexdigest(),
        status=status,
        tags=tags,
        category=category,
        title=title,
        ocr_mode=ocr_mode,
        ocr_pages=ocr_pages,
        allow_no_text=allow_no_text,
        resume_records=resume_records,
        on_page=on_page,
        on_progress=on_progress,
    )


def prepare_import_file(
    path: Path | str,
    filename: Optional[str] = None,
    *,
    digest: Optional[str] = None,
    status: Optional[str] = None,
    tags: Any = None,
    category: str = "",
    title: Optional[str] = None,
    ocr_mode: Optional[str] = None,
    ocr_pages: Optional[Any] = None,
    allow_no_text: bool = False,
    resume_records: Optional[Mapping[int, Mapping[str, Any]]] = None,
    on_page: Optional[Callable[[Mapping[str, Any]], None]] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """从磁盘解析文件；PDF 全程按路径读取，不复制进内存。"""
    source_path = Path(path)
    original = validate_filename(filename or source_path.name)
    suffix = Path(original).suffix.lower()
    try:
        size = source_path.stat().st_size
    except OSError as exc:
        raise IngestError(f"无法读取上传文件：{exc}", "upload_missing") from exc

    data: Optional[bytes] = None
    source: bytes | Path = source_path
    if suffix not in PDF_SUFFIXES:
        try:
            data = source_path.read_bytes()
        except OSError as exc:
            raise IngestError(f"无法读取上传文件：{exc}", "upload_missing") from exc
        source = data

    return _prepare(
        original=original,
        suffix=suffix,
        source=source,
        data=data,
        size=size,
        digest=digest or _sha256_file(source_path),
        status=status,
        tags=tags,
        category=category,
        title=title,
        ocr_mode=ocr_mode,
        ocr_pages=ocr_pages,
        allow_no_text=allow_no_text,
        resume_records=resume_records,
        on_page=on_page,
        on_progress=on_progress,
    )


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f"{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def _manifest_path() -> Path:
    return ORIGINAL_DIR / _MANIFEST_NAME


def _load_manifest() -> Dict[str, Any]:
    try:
        payload = json.loads(_manifest_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _save_manifest(manifest: Mapping[str, Any]) -> None:
    body = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True)
    _atomic_write_bytes(_manifest_path(), (body + "\n").encode("utf-8"))


def find_imported(digest: str) -> Optional[Dict[str, Any]]:
    """按 SHA-256 查找已经写入知识库的文档，用于上传后的快速去重。"""
    if not digest:
        return None
    with _MANIFEST_LOCK:
        manifest = _load_manifest()
    entry = manifest.get(str(digest))
    if not isinstance(entry, dict):
        return None
    source = str(entry.get("source") or "")
    if not source or not (KB_DIR / source).is_file():
        return None
    return {
        "duplicate": True,
        "source": source,
        "title": entry.get("title") or "",
        "original": entry.get("original") or "",
        "imported_at": entry.get("imported_at"),
        "original_path": entry.get("original_path"),
        "pages_dir": entry.get("pages_dir"),
        "document_id": entry.get("document_id"),
        "storage_path": entry.get("storage_path"),
    }


def forget_source(source: str) -> None:
    """从导入清单中移除某个知识库文档的溯源记录。

    删除知识库文档时调用；原始文件备份保留，便于人工恢复。
    """
    with _MANIFEST_LOCK:
        manifest = _load_manifest()
        remaining = {
            digest: entry
            for digest, entry in manifest.items()
            if not (isinstance(entry, dict) and entry.get("source") == source)
        }
        if len(remaining) != len(manifest):
            _save_manifest(remaining)


def _safe_model_slug(model: str) -> str:
    return re.sub(r"[^\w.\-]+", "-", model or "ocr", flags=re.UNICODE).strip("._-")[:50] or "ocr"


def _write_page_artifacts(
    prepared: Mapping[str, Any],
    original_path: Path,
    digest: str,
    *,
    target_dir: Optional[Path] = None,
    document_id: str = "",
) -> Optional[str]:
    """把逐页 Markdown 和元数据写到指定目录，返回目录路径。"""
    records = prepared.get("page_records") or []
    if not records:
        return None

    pages_dir = (
        Path(target_dir)
        if target_dir is not None
        else original_path.parent / f"{original_path.stem}.pages"
    )
    metadata: List[Dict[str, Any]] = []

    for record in records:
        number = int(record.get("page_number") or 0)
        if number < 1:
            continue
        text = str(record.get("text") or "").strip()
        text_path = ""
        if text:
            relative = Path("pages") / f"{number:04d}.md"
            _atomic_write_bytes(pages_dir / relative, text.encode("utf-8"))
            text_path = relative.as_posix()

        alternatives: List[Dict[str, Any]] = []
        for alternative in record.get("alternatives") or []:
            alt_text = str(alternative.get("text") or "").strip()
            alt_path = ""
            if alt_text:
                model_slug = _safe_model_slug(str(alternative.get("model") or ""))
                relative = (
                    Path("pages")
                    / f"{number:04d}-{model_slug}.md"
                )
                _atomic_write_bytes(
                    pages_dir / relative, alt_text.encode("utf-8")
                )
                alt_path = relative.as_posix()
            alternatives.append(
                {
                    "model": alternative.get("model"),
                    "status": alternative.get("status"),
                    "elapsed_ms": alternative.get("elapsed_ms"),
                    "error": alternative.get("error", ""),
                    "text_path": alt_path,
                }
            )

        metadata.append(
            {
                "document_id": document_id or digest[:8],
                "page_number": number,
                "method": record.get("method"),
                "model": record.get("model") or "",
                "status": record.get("status"),
                "elapsed_ms": record.get("elapsed_ms", 0),
                "error": record.get("error", ""),
                "text_path": text_path,
                "alternatives": alternatives,
                "comparison": record.get("comparison"),
            }
        )

    body = json.dumps(metadata, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_bytes(pages_dir / "pages.json", body.encode("utf-8"))
    return str(pages_dir)


def commit_import(
    prepared: Mapping[str, Any],
    data: Optional[bytes] = None,
    *,
    source_path: Optional[Path | str] = None,
    original_path: Optional[Path | str] = None,
    pages_dir: Optional[Path | str] = None,
    document_id: str = "",
    relative_path: str = "",
    target_source: Optional[str] = None,
) -> Dict[str, Any]:
    """把转换结果写入知识库，并保存原始文件。

    ``source_path`` 指向已经存在于受管存储中的上传文件；传入后不会再
    把整个文件读入内存复制一次。``pages_dir`` 用于把逐页结果写入导入
    服务的 ``documents/{document_id}/pages``。
    """
    try:
        KB_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise IngestError(
            f"无法创建知识库目录：{KB_DIR}：{exc}", "kb_missing"
        ) from exc
    if not KB_DIR.is_dir():
        raise IngestError(f"知识库目录不可用：{KB_DIR}", "kb_missing")

    digest = str(prepared["sha256"])
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    original_name = str(prepared["original"])
    size = int(prepared.get("size") or (len(data) if data is not None else 0))

    duplicate = find_imported(digest)
    if duplicate is not None:
        duplicate["title"] = duplicate.get("title") or prepared["title"]
        duplicate["original"] = duplicate.get("original") or original_name
        return duplicate

    with _MANIFEST_LOCK:
        manifest = _load_manifest()
        existing = manifest.get(digest)
        if isinstance(existing, dict):
            source = str(existing.get("source") or "")
            if source and (KB_DIR / source).is_file():
                return {
                    "duplicate": True,
                    "source": source,
                    "title": existing.get("title") or prepared["title"],
                    "original": existing.get("original") or original_name,
                    "imported_at": existing.get("imported_at"),
                    "document_id": existing.get("document_id"),
                    "original_path": existing.get("original_path"),
                    "pages_dir": existing.get("pages_dir"),
                }

        if target_source:
            # 版本更新：直接原子替换旧 Markdown，索引侧看到同一个 source
            # 的内容哈希变化后只重算该文档。
            candidate = (KB_DIR / str(target_source)).resolve()
            if not candidate.is_relative_to(KB_DIR.resolve()):
                raise IngestError("版本替换目标路径不合法。", "invalid_options")
            target = candidate
        else:
            base = _safe_slug(original_name)
            filename = f"{base}-{digest[:8]}.md"
            # 同一内容使用确定性文件名；重试或清单丢失时覆盖同一文件，
            # 而不是生成 -2、-3 之类的重复 Markdown。
            existing_targets = sorted(
                (KB_DIR / "imports").glob(f"*/{filename}")
            )
            target = (
                existing_targets[0]
                if existing_targets
                else KB_DIR / "imports" / day / filename
            )

        _atomic_write_bytes(target, str(prepared["markdown"]).encode("utf-8"))

        if original_path is not None:
            stored_path = Path(original_path)
        elif source_path is not None:
            stored_path = Path(source_path)
        else:
            safe_name = _safe_original_name(original_name)
            stored_path = ORIGINAL_DIR / day / f"{digest[:8]}-{safe_name}"
            if not stored_path.exists():
                _atomic_write_bytes(stored_path, data or b"")

        artifacts_dir = _write_page_artifacts(
            prepared,
            stored_path,
            digest,
            target_dir=Path(pages_dir) if pages_dir is not None else None,
            document_id=document_id,
        )

        source = target.relative_to(KB_DIR).as_posix()
        imported_at = _utc_now()
        manifest[digest] = {
            "source": source,
            "original": original_name,
            "title": prepared["title"],
            "format": prepared["format"],
            "size": size,
            "imported_at": imported_at,
            "original_path": str(stored_path),
            "storage_path": str(stored_path),
            "pages_dir": artifacts_dir,
            "document_id": document_id,
            "relative_path": relative_path,
        }
        if target_source:
            # 同一个 source 只保留当前版本的溯源记录。
            for key, entry in list(manifest.items()):
                if (
                    key != digest
                    and isinstance(entry, dict)
                    and entry.get("source") == source
                ):
                    manifest.pop(key, None)
        _save_manifest(manifest)

    return {
        "duplicate": False,
        "source": source,
        "title": prepared["title"],
        "original": original_name,
        "format": prepared["format"],
        "chars": prepared["chars"],
        "pages": prepared.get("pages"),
        "imported_at": imported_at,
        "original_path": str(stored_path),
        "storage_path": str(stored_path),
        "pages_dir": artifacts_dir,
        "document_id": document_id,
        "relative_path": relative_path,
        "ocr": prepared.get("ocr") or {},
    }


def import_file(
    filename: str, data: bytes, **options: Any
) -> Dict[str, Any]:
    """解析并立即写入，供脚本或测试使用。"""
    prepared = prepare_import(filename, data, **options)
    return commit_import(prepared, data)
