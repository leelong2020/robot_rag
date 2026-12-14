"""检索与问答结果组装。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from .. import errors
from .documents import document_catalog

MAX_QUESTION_CHARS = 2000
MAX_TOP_K = 20


def parse_question(payload: Mapping[str, Any]) -> tuple[str, int]:
    question = payload.get("question")
    if not isinstance(question, str):
        raise errors.ApiError(
            400, "question 必须是字符串。", code="invalid_request"
        )

    question = question.strip()
    if not question:
        raise errors.ApiError(400, "问题不能为空。", code="invalid_request")
    if len(question) > MAX_QUESTION_CHARS:
        raise errors.ApiError(
            400,
            f"问题过长，最多 {MAX_QUESTION_CHARS} 个字符。",
            code="invalid_request",
        )

    top_k = payload.get("top_k", 5)
    if isinstance(top_k, bool) or not isinstance(top_k, int):
        raise errors.ApiError(
            400, "top_k 必须是整数。", code="invalid_request"
        )
    if not 1 <= top_k <= MAX_TOP_K:
        raise errors.ApiError(
            400,
            f"top_k 必须在 1 到 {MAX_TOP_K} 之间。",
            code="invalid_request",
        )

    return question, top_k


def page_text(item: Mapping[str, Any]) -> str:
    start = item.get("page_start")
    end = item.get("page_end")
    if not isinstance(start, int):
        return ""
    if isinstance(end, int) and end > start:
        return f"第 {start}–{end} 页"
    return f"第 {start} 页"


def source_payload(
    item: Mapping[str, Any],
    catalog: Optional[Mapping[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    source = item.get("source") or ""
    meta = (catalog or {}).get(source, {})
    return {
        "source": source,
        "title": meta.get("title") or Path(source).stem,
        "tags": meta.get("tags", []),
        "start_line": item.get("start_line"),
        "end_line": item.get("end_line"),
        "page_start": item.get("page_start"),
        "page_end": item.get("page_end"),
        "page_label": page_text(item),
        "status": item.get("status"),
        "text": item.get("text"),
        "similarity": item.get("similarity"),
        "lexical_score": item.get("lexical_score"),
        "matched_terms": item.get("matched_terms", []),
    }


def search(rag_module: Any, question: str, top_k: int) -> Dict[str, Any]:
    started = time.monotonic()
    catalog = document_catalog(rag_module)
    timings: Dict[str, int] = {}
    try:
        hits = rag_module.retrieve(question, top_k, timings=timings)
    except (SystemExit, ValueError) as exc:
        raise _api_error(exc) from exc
    except Exception as exc:
        raise _api_error(exc) from exc

    result: Dict[str, Any] = {
        "question": question,
        "sources": [source_payload(item, catalog) for item in hits],
        "no_result": not hits,
        "guidance": list(rag_module.NO_RESULT_GUIDANCE) if not hits else [],
        "timings": timings,
    }
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    result["timings"]["total_ms"] = result["elapsed_ms"]
    return result


def ask(rag_module: Any, question: str, top_k: int) -> Dict[str, Any]:
    started = time.monotonic()
    catalog = document_catalog(rag_module)
    try:
        answer = rag_module.ask(question, top_k)
    except (SystemExit, ValueError) as exc:
        raise _api_error(exc) from exc
    except Exception as exc:
        raise _api_error(exc) from exc

    result = {
        "question": question,
        "answer": answer["answer"],
        "sources": [
            source_payload(item, catalog) for item in answer["sources"]
        ],
        "no_result": answer["no_result"],
        "fallback": answer.get("fallback", False),
        "fallback_reason": answer.get("fallback_reason", ""),
        "retrieved_count": answer.get("retrieved_count", 0),
        "notice": answer.get("notice", ""),
        "guidance": answer["guidance"],
        "chat_model": answer["chat_model"],
        "timings": answer.get("timings", {}),
    }
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return result


def _api_error(exc: BaseException) -> errors.ApiError:
    """把 RAG 异常转换成与旧版 Web API 一致的状态码和可读信息。"""
    message = str(exc).strip() or exc.__class__.__name__
    name = exc.__class__.__name__.lower()

    if isinstance(exc, SystemExit):
        if any(
            key in message
            for key in ("索引", "CHAT_MODEL", "Ollama", "Embedding 模型")
        ):
            return errors.ApiError(503, message)
        return errors.ApiError(400, message)

    if isinstance(exc, ValueError):
        return errors.ApiError(400, message)

    if "connect" in name or "timeout" in name or "transport" in name:
        return errors.ApiError(
            502, f"无法连接 Ollama 或请求超时：{message}"
        )

    if "response" in name:
        return errors.ApiError(502, f"Ollama 返回错误：{message}")

    return errors.ApiError(500, f"服务内部错误：{message}")
