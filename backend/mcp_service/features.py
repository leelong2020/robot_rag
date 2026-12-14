"""MCP 与 REST 共用的六项文档能力实现。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from backend.app.errors import ApiError
from backend.app.services import imports as imports_service
from backend.app.services.documents import (
    document_catalog,
    parse_front_matter,
)
from backend.app.services.search import (
    MAX_TOP_K,
    _api_error,
    parse_question,
    source_payload,
)
from src import classify as classify_module
from src import importers as importers_module
from src import ocr as ocr_module

from . import files as files_module
from . import llm as llm_module

DEFAULT_LLM_INPUT_CHARS = 24000
DEFAULT_SUMMARY_POINTS = 5
MAX_SUMMARY_POINTS = 20
MAX_CATEGORIES = 50


def configure(rag_module: Any) -> None:
    """把 Rag 配置同步给导入、OCR 和分类模块。"""
    imports_service.configure(rag_module)


def _max_input_chars(rag_module: Any) -> int:
    return max(
        1000,
        int(getattr(rag_module, "MCP_MAX_INPUT_CHARS", 60000) or 60000),
    )


def _max_result_chars(rag_module: Any) -> int:
    return max(
        1000,
        int(getattr(rag_module, "MCP_MAX_RESULT_CHARS", 200000) or 200000),
    )


def _llm_input_chars(rag_module: Any) -> int:
    return min(_max_input_chars(rag_module), DEFAULT_LLM_INPUT_CHARS)


def _api_from_error(
    exc: BaseException, *, default_status: int = 502
) -> ApiError:
    """把 OCR / 导入 / 分类异常转换成统一 API 错误。"""
    code = getattr(exc, "code", None) or "capability_failed"
    message = str(exc).strip() or exc.__class__.__name__
    if isinstance(exc, (importers_module.IngestError, ocr_module.OcrError)):
        status = (
            503
            if code in {"ocr_model_missing", "ocr_unavailable"}
            else 400
        )
        return ApiError(status, message, code=code)
    if isinstance(exc, classify_module.ClassifyError):
        return ApiError(default_status, message, code=code)
    if isinstance(exc, (SystemExit, ValueError)):
        return ApiError(400, message, code=code)
    return ApiError(default_status, message, code=code)


def _simple_markdown(text: str) -> str:
    value = str(text or "")
    lines = value.lstrip("\ufeff").splitlines()
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() in {"---", "..."}:
                return "\n".join(lines[index + 1 :]).strip()
    return value.strip()


def _title_from_text(text: str) -> str:
    """从 Markdown front matter 或首个一级标题推断标题。"""
    raw = str(text or "")
    meta = parse_front_matter(raw)
    if meta.get("title"):
        return str(meta["title"]).strip()
    for line in raw.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def _page_markdown(records: Sequence[Mapping[str, Any]], *, markers: bool) -> str:
    sections: List[str] = []
    for record in records:
        number = int(record.get("page_number") or 0)
        text = str(record.get("text") or "").strip()
        if markers:
            sections.append(f"<!-- 第 {number} 页 -->\n{text}".strip())
        elif text:
            sections.append(text)
    return "\n\n".join(sections).strip()


def _select_records(
    records: Sequence[Mapping[str, Any]], pages: Any
) -> tuple[List[Mapping[str, Any]], List[int]]:
    total = len(records) or 1
    try:
        selected = ocr_module.parse_page_selection(pages, total)
    except ocr_module.OcrError as exc:
        raise ApiError(400, str(exc), code=exc.code) from exc
    numbers = selected or list(range(1, total + 1))
    by_number = {
        int(record.get("page_number") or 0): record for record in records
    }
    chosen: List[Mapping[str, Any]] = []
    for number in numbers:
        record = by_number.get(number)
        if record is None:
            record = {
                "page_number": number,
                "method": "text",
                "model": "",
                "status": "empty",
                "text": "",
                "error": "",
            }
        chosen.append(record)
    return chosen, numbers


def _ocr_loaded(
    rag_module: Any,
    loaded: files_module.LoadedFile,
    *,
    model: Optional[str] = None,
) -> Dict[str, Any]:
    if not getattr(ocr_module, "ENABLED", True):
        raise ApiError(
            403,
            "OCR 已在配置中禁用，请检查 [ocr] enabled。",
            code="ocr_disabled",
        )
    chosen_model = str(model or ocr_module.PRIMARY_MODEL)
    started = time.monotonic()
    try:
        text = ocr_module.ocr_image(loaded.data, chosen_model)
    except ocr_module.OcrError as exc:
        raise _api_from_error(exc) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_from_error(exc) from exc

    text, truncated = files_module.cap_text(text, _max_result_chars(rag_module))
    return {
        "text": text,
        "markdown": text,
        "model": chosen_model,
        "page": 1,
        "page_count": 1,
        "blocks": [
            {
                "page": 1,
                "index": 1,
                "type": "page",
                "text": text,
                "bbox": None,
            }
        ],
        "source": {
            "file_id": loaded.source,
            "filename": loaded.name,
            "sha256": loaded.sha256,
            "size": loaded.size,
        },
        "truncated": truncated,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def ocr_image(
    rag_module: Any,
    *,
    image_id: Optional[str] = None,
    image_base64: Optional[str] = None,
    filename: Optional[str] = None,
    model: Optional[str] = None,
) -> Dict[str, Any]:
    """识别单张图片中的文字。"""
    loaded = files_module.load_file(
        rag_module,
        file_id=image_id,
        file_base64=image_base64,
        filename=filename,
        default_name="image.png",
    )
    if loaded.kind != "image":
        raise ApiError(
            400,
            f"{loaded.name} 不是图片（识别为 {loaded.suffix}）。",
            code="unsupported_format",
        )
    return _ocr_loaded(rag_module, loaded, model=model)


def parse_document(
    rag_module: Any,
    *,
    file_id: Optional[str] = None,
    file_base64: Optional[str] = None,
    filename: Optional[str] = None,
    pages: Any = None,
    ocr_mode: Optional[str] = None,
    ocr_pages: Any = None,
) -> Dict[str, Any]:
    """解析 PDF / 图片 / DOCX / 文本，返回分页文本和 Markdown。"""
    loaded = files_module.load_file(
        rag_module,
        file_id=file_id,
        file_base64=file_base64,
        filename=filename,
        default_name="document.pdf",
    )

    if loaded.kind == "image":
        result = _ocr_loaded(rag_module, loaded)
        selected, numbers = _select_records(
            [{"page_number": 1, "text": result["text"]}], pages
        )
        result["selected_pages"] = numbers
        result["markdown"] = _page_markdown(selected, markers=False)
        return result

    started = time.monotonic()
    try:
        prepared = importers_module.prepare_import(
            loaded.name,
            loaded.data,
            ocr_mode=ocr_mode or "off",
            ocr_pages=ocr_pages,
            allow_no_text=True,
        )
    except (importers_module.IngestError, ocr_module.OcrError) as exc:
        raise _api_from_error(exc) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_from_error(exc) from exc

    records = list(prepared.get("page_records") or [])
    title = str(prepared.get("title") or Path(loaded.name).stem).strip()
    if loaded.kind == "text":
        try:
            raw_text = loaded.data.decode("utf-8")
        except UnicodeDecodeError:
            raw_text = ""
        inferred = _title_from_text(raw_text)
        if inferred:
            title = inferred
    if not records:
        body = _simple_markdown(str(prepared.get("markdown") or ""))
        records = [
            {
                "page_number": 1,
                "method": "text",
                "model": "",
                "status": "succeeded" if body else "empty",
                "text": body,
                "error": "",
            }
        ]

    selected, numbers = _select_records(records, pages)
    markdown = _page_markdown(selected, markers=len(records) > 1)
    markdown, truncated = files_module.cap_text(
        markdown, _max_result_chars(rag_module)
    )

    page_payload = [
        {
            "page": int(record.get("page_number") or 0),
            "text": str(record.get("text") or ""),
            "method": record.get("method") or "text",
            "model": record.get("model") or "",
            "status": record.get("status") or "succeeded",
            "error": record.get("error") or "",
        }
        for record in selected
    ]

    return {
        "file_id": loaded.source,
        "filename": loaded.name,
        "title": title,
        "format": prepared.get("format") or loaded.suffix,
        "extractor": "pypdf+ocr"
        if (prepared.get("ocr") or {}).get("ocr_pages")
        else "builtin",
        "page_count": len(records),
        "selected_pages": numbers,
        "pages": page_payload,
        "markdown": markdown,
        "warnings": list(prepared.get("warnings") or []),
        "ocr": prepared.get("ocr") or {},
        "chars": len(markdown),
        "truncated": truncated,
        "source": {
            "file_id": loaded.source,
            "filename": loaded.name,
            "sha256": loaded.sha256,
            "size": loaded.size,
        },
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def _resolve_text_input(
    rag_module: Any,
    *,
    text: Optional[str],
    document_id: Optional[str],
    pages: Any = None,
    ocr_mode: Optional[str] = None,
) -> tuple[str, Dict[str, Any]]:
    if bool(text) == bool(document_id):
        raise ApiError(
            400,
            "text 和 document_id 必须且只能提供一个。",
            code="invalid_request",
        )
    if text:
        value = str(text).strip()
        if not value:
            raise ApiError(400, "text 不能为空。", code="invalid_request")
        return value, {"type": "text"}

    parsed = parse_document(
        rag_module,
        file_id=str(document_id),
        pages=pages,
        ocr_mode=ocr_mode,
    )
    value = str(parsed.get("markdown") or "").strip()
    if not value:
        raise ApiError(
            400,
            "文档没有可用的文本。扫描版 PDF 请设置 ocr_mode（auto/ocr）。",
            code="empty_text",
        )
    return value, {
        "type": "document",
        "file_id": parsed.get("file_id"),
        "title": parsed.get("title"),
        "selected_pages": parsed.get("selected_pages"),
    }


def extract_fields(
    rag_module: Any,
    *,
    schema: Dict[str, Any],
    text: Optional[str] = None,
    document_id: Optional[str] = None,
    pages: Any = None,
    instructions: str = "",
    ocr_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """按 JSON Schema 从文本或文档中抽取字段，并返回原文依据。"""
    if not isinstance(schema, dict) or not schema:
        raise ApiError(
            400,
            "schema 必须是描述目标字段的 JSON Schema 对象。",
            code="invalid_request",
        )
    try:
        schema_text = json.dumps(schema, ensure_ascii=False, indent=2)
    except (TypeError, ValueError) as exc:
        raise ApiError(
            400, f"schema 不是合法 JSON：{exc}", code="invalid_request"
        ) from exc

    source_text, source = _resolve_text_input(
        rag_module,
        text=text,
        document_id=document_id,
        pages=pages,
        ocr_mode=ocr_mode,
    )
    source_text, truncated = llm_module.truncate_prompt(
        source_text, _llm_input_chars(rag_module)
    )

    wrapper_schema = {
        "type": "object",
        "properties": {
            "fields": schema,
            "evidence": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "field": {"type": "string"},
                        "quote": {"type": "string"},
                        "page": {"type": "integer"},
                    },
                    "required": ["field", "quote"],
                },
            },
        },
        "required": ["fields", "evidence"],
    }
    extra = str(instructions or "").strip()
    messages = [
        {
            "role": "system",
            "content": (
                "你是严谨的文档字段抽取引擎。只依据用户提供的原文抽取字段，"
                "不要猜测、补全或改写。找不到的字段填 null。evidence 中必须"
                "引用原文中的连续片段，并尽量给出所在页码。只输出 JSON。"
            ),
        },
        {
            "role": "user",
            "content": (
                (f"额外要求：{extra}\n\n" if extra else "")
                + "请按下面的 JSON Schema 输出 fields，并给出 evidence：\n"
                + schema_text
                + "\n\n原文：\n"
                + source_text
            ),
        },
    ]
    parsed = llm_module.chat_json(
        rag_module, messages, schema=wrapper_schema
    )

    fields = parsed.get("fields")
    if not isinstance(fields, dict):
        # 少数模型会忽略外层包装，直接返回字段对象。
        keys = set((schema.get("properties") or {}).keys())
        if keys and keys.issubset(parsed.keys()):
            fields = {key: parsed.get(key) for key in keys}
        else:
            fields = {}

    return {
        "fields": fields,
        "evidence": llm_module.normalize_evidence(parsed.get("evidence")),
        "schema": schema,
        "source": source,
        "model": llm_module.require_chat_model(rag_module),
        "input_chars": len(source_text),
        "truncated": truncated,
    }


def summarize_text(
    rag_module: Any,
    *,
    text: Optional[str] = None,
    document_id: Optional[str] = None,
    pages: Any = None,
    requirements: str = "",
    language: str = "zh",
    max_points: int = DEFAULT_SUMMARY_POINTS,
    ocr_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """生成摘要和要点。"""
    if isinstance(max_points, bool) or not isinstance(max_points, int):
        raise ApiError(400, "max_points 必须是整数。", code="invalid_request")
    if not 1 <= max_points <= MAX_SUMMARY_POINTS:
        raise ApiError(
            400,
            f"max_points 必须在 1 到 {MAX_SUMMARY_POINTS} 之间。",
            code="invalid_request",
        )

    source_text, source = _resolve_text_input(
        rag_module,
        text=text,
        document_id=document_id,
        pages=pages,
        ocr_mode=ocr_mode,
    )
    source_text, truncated = llm_module.truncate_prompt(
        source_text, _llm_input_chars(rag_module)
    )
    schema = {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "key_points": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": max_points,
            },
        },
        "required": ["summary", "key_points"],
    }
    extra = str(requirements or "").strip()
    messages = [
        {
            "role": "system",
            "content": (
                "你是机器人技术资料摘要助手。只依据原文总结，不补充外部知识，"
                "保留型号、参数、错误码和操作步骤等关键事实。只输出 JSON。"
            ),
        },
        {
            "role": "user",
            "content": (
                f"语言：{language}\n"
                f"最多 {max_points} 条要点。\n"
                + (f"摘要要求：{extra}\n" if extra else "")
                + "\n原文：\n"
                + source_text
            ),
        },
    ]
    parsed = llm_module.chat_json(rag_module, messages, schema=schema)
    points = parsed.get("key_points")
    if not isinstance(points, list):
        points = []
    points = [str(item).strip() for item in points if str(item).strip()]
    return {
        "summary": str(parsed.get("summary") or "").strip(),
        "key_points": points[:max_points],
        "source": source,
        "model": llm_module.require_chat_model(rag_module),
        "input_chars": len(source_text),
        "truncated": truncated,
    }


def _normalize_categories(
    categories: Optional[Sequence[Any]],
) -> List[Dict[str, str]]:
    if not categories:
        return [
            {
                "name": name,
                "label": classify_module.CATEGORY_LABELS.get(name, name),
                "description": text,
            }
            for name, text in classify_module.CATEGORIES.items()
        ]
    if not isinstance(categories, (list, tuple)):
        raise ApiError(
            400, "categories 必须是数组。", code="invalid_request"
        )
    if not 2 <= len(categories) <= MAX_CATEGORIES:
        raise ApiError(
            400,
            f"categories 数量必须在 2 到 {MAX_CATEGORIES} 之间。",
            code="invalid_request",
        )

    normalized: List[Dict[str, str]] = []
    seen: set[str] = set()
    for item in categories:
        if isinstance(item, str):
            name = item.strip()
            label = name
            description = ""
        elif isinstance(item, Mapping):
            name = str(item.get("name") or item.get("label") or "").strip()
            label = str(item.get("label") or name).strip()
            description = str(item.get("description") or "").strip()
        else:
            raise ApiError(
                400,
                "categories 的每一项必须是字符串或包含 name/label 的对象。",
                code="invalid_request",
            )
        if not name:
            raise ApiError(
                400, "categories 中不能有空名称。", code="invalid_request"
            )
        if len(name) > 64:
            raise ApiError(
                400, "类别名称最长 64 个字符。", code="invalid_request"
            )
        if name in seen:
            raise ApiError(
                400, f"类别名称重复：{name}", code="invalid_request"
            )
        seen.add(name)
        normalized.append(
            {"name": name, "label": label or name, "description": description}
        )
    return normalized


def classify_text(
    rag_module: Any,
    *,
    text: Optional[str] = None,
    document_id: Optional[str] = None,
    pages: Any = None,
    categories: Optional[Sequence[Any]] = None,
    title: str = "",
    ocr_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """把文本归入给定的允许类别，并返回判断依据。"""
    source_text, source = _resolve_text_input(
        rag_module,
        text=text,
        document_id=document_id,
        pages=pages,
        ocr_mode=ocr_mode,
    )
    source_text, truncated = llm_module.truncate_prompt(
        source_text, _llm_input_chars(rag_module)
    )
    allowed = _normalize_categories(categories)
    names = [item["name"] for item in allowed]
    catalog = "\n".join(
        f"- {item['name']}（{item['label']}）：{item['description']}"
        for item in allowed
    )
    schema = {
        "type": "object",
        "properties": {
            "category": {"type": "string", "enum": names},
            "confidence": {"type": "number"},
            "rationale": {"type": "string"},
        },
        "required": ["category", "confidence", "rationale"],
    }
    messages = [
        {
            "role": "system",
            "content": (
                "你是技术资料分类器。只能从给定类别中选择一个，依据原文中的"
                "主题词、结构和用途判断，不要被标题单独误导。只输出 JSON。"
            ),
        },
        {
            "role": "user",
            "content": (
                (f"标题：{str(title).strip()}\n" if str(title).strip() else "")
                + "允许类别：\n"
                + catalog
                + "\n\n文本：\n"
                + source_text
            ),
        },
    ]
    parsed = llm_module.chat_json(rag_module, messages, schema=schema)
    category = str(parsed.get("category") or "").strip()
    if category not in names:
        raise ApiError(
            502,
            f"分类模型返回了未知类别：{category!r}",
            code="classify_invalid_response",
        )
    try:
        confidence = float(parsed.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = min(1.0, max(0.0, confidence))

    return {
        "category": category,
        "label": next(
            item["label"] for item in allowed if item["name"] == category
        ),
        "confidence": round(confidence, 4),
        "rationale": str(parsed.get("rationale") or "").strip(),
        "categories": allowed,
        "source": source,
        "model": llm_module.require_chat_model(rag_module),
        "truncated": truncated,
    }


_FILTER_KEYS = {
    "source",
    "path_prefix",
    "category",
    "status",
    "tags",
    "tags_any",
    "title_contains",
}


def _string_list(value: Any, name: str) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if not isinstance(value, (list, tuple)):
        raise ApiError(
            400, f"filters.{name} 必须是字符串或字符串数组。",
            code="invalid_request",
        )
    return [str(item).strip() for item in value if str(item).strip()]


def _parse_filters(raw: Any) -> Dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ApiError(
            400, "filters 必须是对象。", code="invalid_request"
        )
    unknown = set(raw) - _FILTER_KEYS
    if unknown:
        raise ApiError(
            400,
            f"filters 包含未知字段：{', '.join(sorted(unknown))}",
            code="invalid_request",
        )
    filters: Dict[str, Any] = {}
    for key in ("source", "path_prefix", "category", "status", "title_contains"):
        value = raw.get(key)
        if value is not None:
            text = str(value).strip()
            if text:
                filters[key] = text
    for key in ("tags", "tags_any"):
        values = _string_list(raw.get(key), key)
        if values:
            filters[key] = values
    return filters


def _matches_filters(
    item: Mapping[str, Any],
    meta: Mapping[str, Any],
    filters: Mapping[str, Any],
) -> bool:
    source = str(item.get("source") or meta.get("source") or "")
    if "source" in filters and source != filters["source"]:
        return False
    if "path_prefix" in filters and not source.startswith(
        str(filters["path_prefix"])
    ):
        return False
    if "category" in filters and str(meta.get("category") or "") != filters[
        "category"
    ]:
        return False
    if "status" in filters and str(meta.get("status") or "") != filters["status"]:
        return False
    title = str(meta.get("title") or "")
    if "title_contains" in filters and filters["title_contains"].lower() not in (
        title.lower()
    ):
        return False
    tags = {str(tag) for tag in (meta.get("tags") or [])}
    if "tags" in filters and not set(filters["tags"]).issubset(tags):
        return False
    if "tags_any" in filters and not tags.intersection(filters["tags_any"]):
        return False
    return True


def _knowledge_base_id(rag_module: Any) -> str:
    return Path(rag_module.KB_DIR).name or "default"


def knowledge_bases(rag_module: Any) -> Dict[str, Any]:
    kb_dir = Path(rag_module.KB_DIR)
    try:
        total = len(document_catalog(rag_module))
    except Exception:  # noqa: BLE001 - 目录不可读时仍返回基本信息
        total = 0
    return {
        "knowledge_bases": [
            {
                "id": _knowledge_base_id(rag_module),
                "name": kb_dir.name,
                "path": str(kb_dir),
                "documents": total,
                "default": True,
            }
        ]
    }


def search_knowledge(
    rag_module: Any,
    *,
    question: str,
    knowledge_base_id: Optional[str] = None,
    top_k: int = 5,
    filters: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """在知识库中检索原文片段。"""
    question, top_k = parse_question({"question": question, "top_k": top_k})
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        raise ApiError(400, "top_k 必须是整数。", code="invalid_request")
    if not 1 <= top_k <= MAX_TOP_K:
        raise ApiError(
            400,
            f"top_k 必须在 1 到 {MAX_TOP_K} 之间。",
            code="invalid_request",
        )

    requested = str(knowledge_base_id or "").strip()
    current_id = _knowledge_base_id(rag_module)
    if requested and requested not in {
        current_id,
        str(Path(rag_module.KB_DIR)),
        "default",
    }:
        raise ApiError(
            404,
            f"知识库 {requested!r} 不存在。当前可用：{current_id}",
            code="knowledge_base_not_found",
        )

    parsed_filters = _parse_filters(filters)
    started = time.monotonic()
    try:
        catalog = document_catalog(rag_module)
    except Exception:  # noqa: BLE001
        catalog = {}

    candidate_k = min(50, max(top_k * 5, top_k))
    timings: Dict[str, int] = {}
    try:
        hits = rag_module.retrieve(question, candidate_k, timings=timings)
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc

    filtered: List[Mapping[str, Any]] = []
    for item in hits:
        source = str(item.get("source") or "")
        meta = catalog.get(source, {})
        if _matches_filters(item, meta, parsed_filters):
            filtered.append(item)
        if len(filtered) >= top_k:
            break

    results: List[Dict[str, Any]] = []
    for rank, item in enumerate(filtered, start=1):
        payload = source_payload(item, catalog)
        payload["rank"] = rank
        payload["relevance"] = item.get("similarity")
        payload["knowledge_base_id"] = current_id
        results.append(payload)

    result: Dict[str, Any] = {
        "question": question,
        "knowledge_base": {
            "id": current_id,
            "path": str(Path(rag_module.KB_DIR)),
        },
        "filters": parsed_filters,
        "results": results,
        "no_result": not results,
        "guidance": list(getattr(rag_module, "NO_RESULT_GUIDANCE", []))
        if not results
        else [],
        "timings": timings,
    }
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    result["timings"]["total_ms"] = result["elapsed_ms"]
    return result
