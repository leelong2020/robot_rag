"""检索与问答接口。"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends

from ..deps import get_rag
from ..services import search

router = APIRouter(prefix="/api", tags=["search"])


@router.post("/search")
def search_documents(
    payload: Dict[str, Any] = Body(...),
    rag: Any = Depends(get_rag),
) -> dict:
    question, top_k = search.parse_question(payload)
    return search.search(rag, question, top_k)


@router.post("/ask")
def ask_question(
    payload: Dict[str, Any] = Body(...),
    rag: Any = Depends(get_rag),
) -> dict:
    question, top_k = search.parse_question(payload)
    return search.ask(rag, question, top_k)
