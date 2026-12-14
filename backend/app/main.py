"""RoboDocs Lab 的 FastAPI 应用入口。

前端与后端完全分离：

- 开发时前端运行在 Vite（默认 5173），通过 ``/api`` 代理访问本服务；
- 生产构建后，``frontend/dist`` 由本服务托管，API 与页面同源；
- 未构建前端时 API 仍可使用，根路径会返回构建提示。

默认只监听 127.0.0.1。该服务没有登录和权限控制，不要直接暴露到公网。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any, Optional, Sequence
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .errors import ApiError, error_payload
from .routers import documents, imports, index, ingestion, search, system, uploads
from .services import documents as documents_service
from .services import imports as imports_service
from .services.indexer import IndexTask
from .services.ingestion import IngestionWorker

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
MAX_BODY_BYTES = 64 * 1024
MULTIPART_OVERHEAD_BYTES = 2 * 1024 * 1024

logger = logging.getLogger("robot_rag.api")


def load_rag_module():
    from src import rag

    return rag


def _cors_origins() -> list[str]:
    raw = os.getenv("RAG_CORS_ORIGINS", "")
    if raw.strip():
        return [item.strip() for item in raw.split(",") if item.strip()]
    return [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ]


def _body_limit(path: str, rag: Any) -> int:
    if path in {"/api/import", "/api/import/preview"}:
        return max(
            imports_service.max_batch_bytes(),
            imports_service.max_pdf_bytes(),
        ) + MULTIPART_OVERHEAD_BYTES
    if path.startswith("/api/uploads/"):
        return (
            max(
                imports_service.max_pdf_bytes(),
                imports_service.max_file_bytes(),
            )
            + MULTIPART_OVERHEAD_BYTES
        )
    if path == "/api/document":
        return documents_service.body_limit(rag)
    return MAX_BODY_BYTES


def create_app(
    *,
    rag_module: Optional[Any] = None,
    static_dir: Optional[Path] = None,
) -> FastAPI:
    """创建 FastAPI 应用；测试可以注入桩模块和临时静态目录。"""
    rag = rag_module or load_rag_module()
    imports_service.configure(rag)

    app = FastAPI(
        title="RoboDocs Lab API",
        version="0.2.0",
        description="本地机器人文档解析、检索与知识问答 API",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.rag = rag
    app.state.index_task = IndexTask()
    app.state.ingestion_worker = IngestionWorker(
        rag,
        app.state.index_task,
        max_retries=getattr(rag, "IMPORT_MAX_RETRIES", 2),
    )
    app.state.static_dir = Path(static_dir) if static_dir else FRONTEND_DIST

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = urlsplit(request.url.path).path
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                length = int(content_length)
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content=error_payload(
                        "Content-Length 不合法。", "invalid_request"
                    ),
                )
            limit = _body_limit(path, rag)
            if length > limit:
                return JSONResponse(
                    status_code=413,
                    content=error_payload(
                        f"请求体过大，最多 {limit // (1024 * 1024) or 1} MB。",
                        "payload_too_large",
                    ),
                )

        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        content_type = response.headers.get("content-type", "")
        if content_type.startswith("text/html") and not path.startswith(
            "/api/docs"
        ):
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; connect-src 'self' ws: wss:; "
                "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
            )
        return response

    @app.exception_handler(ApiError)
    async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(exc.message, exc.code),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", [])[1:])
        message = first.get("msg", "请求参数不合法")
        detail = f"{location}：{message}" if location else message
        return JSONResponse(
            status_code=400,
            content=error_payload(f"请求参数不合法：{detail}", "invalid_request"),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(
        _: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        message = str(exc.detail)
        if exc.status_code == 404:
            message = "页面或接口不存在。"
        elif exc.status_code == 405:
            message = "请求方法不被允许。"
        code = "not_found" if exc.status_code == 404 else "http_error"
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(message, code),
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(
        _: Request, exc: Exception
    ) -> JSONResponse:
        logger.error(
            "未处理的服务端异常：%s",
            exc,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        return JSONResponse(
            status_code=500,
            content=error_payload(
                f"服务内部错误：{exc}", "internal_error"
            ),
        )

    app.include_router(system.router)
    app.include_router(documents.router)
    app.include_router(search.router)
    app.include_router(imports.router)
    app.include_router(uploads.router)
    app.include_router(ingestion.router)
    app.include_router(index.router)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        return Response(status_code=204)

    assets = Path(app.state.static_dir) / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"],
        include_in_schema=False,
    )
    def frontend(full_path: str, request: Request) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            raise ApiError(404, "接口不存在。", code="not_found")
        if request.method not in {"GET", "HEAD"}:
            raise ApiError(405, "请求方法不被允许。", code="http_error")

        dist = Path(request.app.state.static_dir)
        index_file = dist / "index.html"
        if not index_file.is_file():
            return JSONResponse(
                status_code=503,
                content=error_payload(
                    "前端尚未构建。请在 frontend 目录执行 "
                    "pnpm install && pnpm run build，或使用 pnpm run dev "
                    "启动开发服务器。",
                    "frontend_not_built",
                ),
            )

        if full_path:
            candidate = (dist / full_path).resolve()
            if candidate.is_relative_to(dist.resolve()) and candidate.is_file():
                return FileResponse(candidate)

        # 前端使用 history 路由；未知的无后缀路径回退到 index.html。
        if full_path and "." in Path(full_path).name:
            raise ApiError(404, "页面或接口不存在。", code="not_found")
        return FileResponse(index_file)

    return app


def run_web(
    settings: Any,
    *,
    host: Optional[str] = None,
    port: Optional[int] = None,
    rag_module: Optional[Any] = None,
    open_browser: bool = False,
) -> int:
    import uvicorn

    module = rag_module or load_rag_module()
    module.apply_settings(settings)

    bind_host = host or settings.web_host
    bind_port = settings.web_port if port is None else port
    app = create_app(rag_module=module)
    app.state.ingestion_worker.start()

    shown_host = "127.0.0.1" if bind_host in {"0.0.0.0", "::"} else bind_host
    url = f"http://{shown_host}:{bind_port}/"

    print(f"FastAPI 后端已启动：{url}")
    print(f"API 文档：{url}api/docs")
    print(f"Embedding 模型：{module.EMBED_MODEL}")
    print(f"对话模型：{module.CHAT_MODEL or '未配置（只能检索，不能生成回答）'}")
    print("前端开发模式：cd frontend && pnpm run dev")
    print("一键启动前后端：./run.sh dev")
    print("按 Ctrl+C 停止。")

    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    try:
        uvicorn.run(app, host=bind_host, port=bind_port, log_level="info")
    except KeyboardInterrupt:
        print("\n正在停止 Web 服务…")

    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="机器人运维知识库 RAG 的 FastAPI 后端入口"
    )
    parser.add_argument(
        "--host",
        default=None,
        help="监听地址，默认读取 config.toml 的 [web] host",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="监听端口，默认读取 config.toml 的 [web] port",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="TOML 配置文件路径，默认使用仓库根目录的 config.toml",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="启动后自动打开浏览器",
    )
    args = parser.parse_args(argv)

    module = load_rag_module()
    try:
        settings = module.load_settings(args.config)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 1

    return run_web(
        settings,
        host=args.host,
        port=args.port,
        rag_module=module,
        open_browser=args.open,
    )


if __name__ == "__main__":
    raise SystemExit(main())
