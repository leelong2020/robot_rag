"""健康检查与生效配置。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from . import imports as imports_service


def index_status(rag_module: Any) -> Dict[str, Any]:
    """检查索引是否可用，返回页面展示的三层存储摘要。"""
    try:
        index = rag_module.load_index()
    except SystemExit as exc:
        return {"ready": False, "error": str(exc)}
    except Exception as exc:  # 防止健康检查本身导致页面不可用
        return {"ready": False, "error": f"索引检查失败：{exc}"}

    manifest: Dict[str, Any] = dict(getattr(index, "manifest", {}) or {})
    layout = manifest.get("storage_layout")
    if not isinstance(layout, dict):
        layout = {}

    return {
        "ready": True,
        "files": manifest.get("files"),
        "chunks": int(getattr(index, "chunks", 0)),
        "dimension": int(getattr(index, "dimension", 0)),
        "embedding_model": manifest.get("embedding_model"),
        "created_at": manifest.get("created_at"),
        "chunk_size": manifest.get("chunk_size"),
        "chunk_overlap_ratio": manifest.get("chunk_overlap_ratio"),
        "vector_backend": manifest.get("vector_backend"),
        "collection": manifest.get("collection"),
        "storage": {
            "hot": layout.get("hot", {}),
            "warm": layout.get("warm", {}),
            "cold": layout.get("cold", {}),
        },
    }


def health_payload(rag_module: Any) -> Dict[str, Any]:
    index = index_status(rag_module)
    chat_model = rag_module.CHAT_MODEL
    ready = bool(index.get("ready")) and bool(chat_model)
    return {
        "ok": ready,
        "index": index,
        "models": {
            "host": getattr(rag_module, "HOST", ""),
            "embedding": rag_module.EMBED_MODEL,
            "chat": chat_model,
        },
        "paths": {
            "knowledge": str(rag_module.KB_DIR),
            "index": str(rag_module.INDEX_DIR),
        },
        "vector": {
            "backend": getattr(rag_module, "VECTOR_BACKEND", "chroma"),
            "mode": "embedded",
            "collection": index.get("collection"),
        },
        "retrieval": {
            "min_score": rag_module.MIN_SCORE,
            "min_lexical": rag_module.MIN_LEXICAL,
            "semantic_only_score": rag_module.SEMANTIC_ONLY_SCORE,
            "allow_general_fallback": getattr(
                rag_module, "ALLOW_GENERAL_FALLBACK", False
            ),
        },
    }


def simple_health(rag_module: Any) -> Dict[str, Any]:
    payload = health_payload(rag_module)
    return {
        "ok": payload["ok"],
        "index_ready": payload["index"].get("ready", False),
        "chat_model": payload["models"].get("chat", ""),
        "embedding_model": payload["models"].get("embedding", ""),
    }


def config_payload(rag_module: Any) -> Dict[str, Any]:
    index_dir = Path(rag_module.INDEX_DIR)
    capabilities = imports_service.capabilities()
    return {
        "embedding_model": rag_module.EMBED_MODEL,
        "chat_model": rag_module.CHAT_MODEL,
        "retrieval": {
            "min_score": rag_module.MIN_SCORE,
            "min_lexical": rag_module.MIN_LEXICAL,
            "semantic_only_score": rag_module.SEMANTIC_ONLY_SCORE,
            "allow_general_fallback": getattr(
                rag_module, "ALLOW_GENERAL_FALLBACK", False
            ),
            "candidate_pool": getattr(
                rag_module, "RETRIEVAL_CANDIDATE_POOL", None
            ),
        },
        "vector": {
            "backend": getattr(rag_module, "VECTOR_BACKEND", "chroma"),
            "mode": "embedded",
            "collection": getattr(rag_module, "VECTOR_COLLECTION", ""),
        },
        "storage": {
            "hot": {
                "backend": getattr(rag_module, "VECTOR_BACKEND", "chroma"),
                "mode": "embedded",
                "path": str(index_dir / "chroma"),
            },
            "warm": {
                "backend": "sqlite",
                "path": str(index_dir / "warm"),
            },
            "cold": {
                "backend": "filesystem",
                "path": str(rag_module.KB_DIR),
            },
        },
        "web": {
            "host": getattr(rag_module, "WEB_HOST", ""),
            "port": getattr(rag_module, "WEB_PORT", None),
        },
        "mcp": {
            "enabled": getattr(rag_module, "MCP_ENABLED", True),
            "host": getattr(rag_module, "MCP_HOST", ""),
            "port": getattr(rag_module, "MCP_PORT", None),
            "token_configured": bool(
                getattr(rag_module, "MCP_TOKEN", "")
            ),
            "tools": [
                "ocr_image",
                "parse_document",
                "extract_fields",
                "summarize_text",
                "classify_text",
                "search_knowledge",
            ],
        },
        "ocr": capabilities["ocr"],
        "classification": capabilities["classification"],
        "scheduler": {
            "max_active_inference_jobs": getattr(
                rag_module, "SCHEDULER_MAX_ACTIVE_INFERENCE_JOBS", 1
            ),
            "pause_ingestion_during_chat": getattr(
                rag_module,
                "SCHEDULER_PAUSE_INGESTION_DURING_CHAT",
                True,
            ),
        },
        "limits": {
            "max_question_chars": 2000,
            "max_top_k": 20,
        },
    }
