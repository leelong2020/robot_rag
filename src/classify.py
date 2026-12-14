"""使用 Ollama System One 决策模型进行文档分类。

Tev1 使用 /v1/systemone 接口，而不是普通聊天接口。分类结果只是建议，
前端必须让用户确认或修改，不能直接当作可信等级。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import httpx

try:
    from .inference import inference_slot
except ImportError:  # pragma: no cover - 直接执行脚本时走这里
    from inference import inference_slot

CATEGORIES: Dict[str, str] = {
    "hardware_manual": "设备手册：硬件接线、供电、接口、引脚、规格参数、开发板使用说明",
    "communication_protocol": "通信协议：串口、CAN、Modbus、报文格式、寄存器地址、通信参数",
    "troubleshooting": "故障排查：故障现象、错误码、日志、排查步骤、维修记录",
    "research_paper": "论文资料：算法、实验、性能评估、学术研究",
    "other": "其他：无法归入以上类别的资料",
}

CATEGORY_LABELS = {
    "hardware_manual": "设备手册",
    "communication_protocol": "通信协议",
    "troubleshooting": "故障记录",
    "research_paper": "论文资料",
    "other": "其他",
}

ENABLED = True
HOST = "http://127.0.0.1:11434"
MODEL = "tev1:4b"
TIMEOUT_SECONDS = 60.0
REQUIRE_CONFIRMATION = True
MAX_STATE_CHARS = 8_000


class ClassifyError(ValueError):
    """可预期的分类失败，携带给前端展示的错误码。"""

    def __init__(self, message: str, code: str = "classify_failed") -> None:
        super().__init__(message)
        self.code = code


def configure(
    *,
    enabled: Optional[bool] = None,
    host: Optional[str] = None,
    model: Optional[str] = None,
    timeout_seconds: Optional[float] = None,
    require_confirmation: Optional[bool] = None,
) -> None:
    global ENABLED, HOST, MODEL, TIMEOUT_SECONDS, REQUIRE_CONFIRMATION

    if enabled is not None:
        ENABLED = bool(enabled)
    if host is not None:
        HOST = str(host)
    if model is not None:
        MODEL = str(model)
    if timeout_seconds is not None:
        TIMEOUT_SECONDS = float(timeout_seconds)
    if require_confirmation is not None:
        REQUIRE_CONFIRMATION = bool(require_confirmation)


def get_capabilities() -> Dict[str, Any]:
    return {
        "enabled": ENABLED,
        "model": MODEL,
        "require_confirmation": REQUIRE_CONFIRMATION,
        "categories": [
            {"name": name, "label": CATEGORY_LABELS[name], "description": text}
            for name, text in CATEGORIES.items()
        ],
    }


def _build_state(title: str, excerpt: str) -> str:
    excerpt = " ".join(str(excerpt or "").split())
    if len(excerpt) > MAX_STATE_CHARS:
        excerpt = excerpt[:MAX_STATE_CHARS].rstrip() + "…"
    return f"标题：{title.strip()}\n\n正文节选：\n{excerpt}"


def classify_document(title: str, excerpt: str) -> Dict[str, Any]:
    """返回分类建议，不写入知识库。"""
    if not ENABLED:
        raise ClassifyError(
            "自动分类已在配置中禁用，请检查 [classify] enabled 配置。",
            "classify_disabled",
        )
    title = str(title or "").strip()
    excerpt = str(excerpt or "").strip()
    if not title and not excerpt:
        raise ClassifyError("缺少用于分类的标题或正文。", "invalid_request")

    payload = {
        "model": MODEL,
        "state": _build_state(title, excerpt),
        "questions": {
            "category": {
                "type": "choice",
                "instructions": (
                    "根据标题和正文节选，判断这份机器人技术资料最接近哪一类。"
                    "只做资料归类，不要判断内容是否正确。"
                ),
                "criteria": CATEGORIES,
            }
        },
        "keep_alive": "5m",
    }

    try:
        with inference_slot():
            response = httpx.post(
                f"{HOST.rstrip('/')}/v1/systemone",
                json=payload,
                timeout=TIMEOUT_SECONDS,
            )
    except httpx.HTTPError as exc:
        raise ClassifyError(
            f"无法连接 Ollama System One 接口（{HOST}）：{exc}",
            "classify_unavailable",
        ) from exc

    if response.status_code == 404:
        raise ClassifyError(
            f"分类模型 {MODEL!r} 不可用，请先执行：ollama pull {MODEL}",
            "classify_model_missing",
        )
    if response.status_code >= 400:
        detail = response.text.strip()[:500]
        raise ClassifyError(
            f"分类模型调用失败（HTTP {response.status_code}）：{detail}",
            "classify_failed",
        )

    try:
        body = response.json()
        answer = body["answers"]["category"]
        choice = str(answer["choice"])
        probabilities = {
            str(key): float(value)
            for key, value in (answer.get("probabilities") or {}).items()
        }
        confidence = float(answer.get("confidence") or 0.0)
    except (ValueError, KeyError, TypeError) as exc:
        raise ClassifyError(
            "分类模型返回结果格式不正确。", "classify_invalid_response"
        ) from exc

    if choice not in CATEGORIES:
        raise ClassifyError(
            f"分类模型返回了未知类别：{choice!r}",
            "classify_invalid_response",
        )

    return {
        "category": choice,
        "label": CATEGORY_LABELS[choice],
        "confidence": round(confidence, 4),
        "probabilities": probabilities,
        "model": MODEL,
        "requires_confirmation": REQUIRE_CONFIRMATION,
        "note": (
            "confidence 只表示该问题上的分布集中程度，不代表分类一定正确；"
            "请人工确认或修改。"
        ),
    }
