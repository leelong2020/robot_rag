"""系统信息接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from ..deps import get_rag
from ..services import system

router = APIRouter(tags=["system"])


@router.get("/api/health")
def health(rag: Any = Depends(get_rag)) -> dict:
    return system.health_payload(rag)


@router.get("/health")
def root_health(rag: Any = Depends(get_rag)) -> dict:
    """供探活、监控或反向代理使用的简版健康检查。"""
    return system.simple_health(rag)


@router.get("/api/config")
def config(rag: Any = Depends(get_rag)) -> dict:
    return system.config_payload(rag)
