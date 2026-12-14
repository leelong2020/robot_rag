"""MCP 工具共用的 Ollama 对话调用。

统一走项目的推理闸门（``inference_slot``），避免低算力机器上多个
OCR、Embedding 和对话任务同时抢占显存。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

from ollama import Client

from backend.app.errors import ApiError
from src.inference import inference_slot

MODEL_TIMEOUT_SECONDS = 300.0
MAX_PROMPT_CHARS = 24000


def require_chat_model(rag_module: Any) -> str:
    model = str(getattr(rag_module, "CHAT_MODEL", "") or "").strip()
    if not model:
        raise ApiError(
            503,
            "未配置对话模型（[ollama] chat_model），无法执行该能力。",
            code="chat_model_missing",
        )
    return model


def _message_value(response: Any, key: str) -> Any:
    message = (
        response.get("message")
        if isinstance(response, Mapping)
        else getattr(response, "message", None)
    )
    if isinstance(message, Mapping):
        return message.get(key)
    return getattr(message, key, None)


def _strip_json_fence(text: str) -> str:
    value = str(text or "").strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n?(.*?)\n?```", value, re.S | re.I)
    if fenced:
        value = fenced.group(1).strip()
    return value


def chat_completion(
    rag_module: Any,
    messages: Sequence[Mapping[str, Any]],
    *,
    schema: Optional[Dict[str, Any]] = None,
    temperature: float = 0.0,
) -> str:
    """调用对话模型，返回原始文本。"""
    model = require_chat_model(rag_module)
    host = str(getattr(rag_module, "HOST", "http://127.0.0.1:11434"))
    try:
        with inference_slot():
            client = Client(host=host, timeout=MODEL_TIMEOUT_SECONDS)
            kwargs: Dict[str, Any] = {
                "model": model,
                "messages": list(messages),
                "options": {"temperature": temperature},
                "keep_alive": "5m",
            }
            if schema is not None:
                kwargs["format"] = schema
            response = client.chat(**kwargs)
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转换成可读的 API 错误
        raise ApiError(
            502,
            f"调用对话模型 {model!r} 失败：{exc}",
            code="chat_failed",
        ) from exc

    content = _message_value(response, "content")
    text = str(content or "").strip()
    if not text:
        raise ApiError(
            502,
            f"对话模型 {model!r} 没有返回内容。",
            code="chat_empty_result",
        )
    return text


def chat_json(
    rag_module: Any,
    messages: Sequence[Mapping[str, Any]],
    *,
    schema: Dict[str, Any],
    temperature: float = 0.0,
) -> Dict[str, Any]:
    """调用对话模型并解析 JSON 对象。"""
    text = chat_completion(
        rag_module,
        messages,
        schema=schema,
        temperature=temperature,
    )
    cleaned = _strip_json_fence(text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ApiError(
            502,
            "对话模型返回的不是合法 JSON："
            f"{cleaned[:300]!r}",
            code="chat_invalid_json",
        ) from exc
    if not isinstance(parsed, dict):
        raise ApiError(
            502,
            "对话模型返回的 JSON 不是对象。",
            code="chat_invalid_json",
        )
    return parsed


def truncate_prompt(text: str, limit: int = MAX_PROMPT_CHARS) -> tuple[str, bool]:
    value = str(text or "")
    if len(value) <= limit:
        return value, False
    return value[:limit].rstrip() + "\n\n…（输入已截断）", True


def normalize_evidence(value: Any) -> List[Dict[str, Any]]:
    """清洗模型返回的原文依据列表。"""
    if not isinstance(value, list):
        return []
    cleaned: List[Dict[str, Any]] = []
    for item in value[:50]:
        if not isinstance(item, Mapping):
            continue
        field = str(item.get("field") or "").strip()
        quote = str(item.get("quote") or "").strip()
        if not field and not quote:
            continue
        page = item.get("page")
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            page = None
        cleaned.append(
            {
                "field": field,
                "quote": quote,
                "page": page,
            }
        )
    return cleaned
