"""FastMCP 服务、Token 鉴权和同端口 REST 接口。"""

from __future__ import annotations

import hmac
import json
import logging
from typing import Annotated, Any, Dict, List, Optional, Sequence

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from backend.app.errors import ApiError, error_payload
from src import importers as importers_module

from . import features

logger = logging.getLogger("robot_rag.mcp")

SERVICE_NAME = "robodocs-lab-mcp"
SERVICE_VERSION = "0.1.0"
PUBLIC_PATHS = {"/health"}
# 默认只信任本机回环地址。经反向代理访问时由代理改写 Host，
# 或通过 [mcp] allowed_hosts / MCP_ALLOWED_HOSTS 显式追加。
DEFAULT_ALLOWED_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")
TOOL_NAMES = [
    "ocr_image",
    "parse_document",
    "extract_fields",
    "summarize_text",
    "classify_text",
    "search_knowledge",
]

MCP_INSTRUCTIONS = """\
RoboDocs Lab 本地机器人文档能力服务。

可用工具：
- ocr_image：识别图片文字；
- parse_document：解析 PDF/图片/DOCX/文本，返回分页文本和 Markdown；
- extract_fields：按 JSON Schema 抽取字段并给出原文依据；
- summarize_text：生成摘要和要点；
- classify_text：在允许类别中分类并给出依据；
- search_knowledge：检索本地知识库原文片段。

文件参数 file_id / image_id 可以是知识库目录或原始导入目录中的相对路径，
也可以使用 kb: 或 imports: 前缀；也可以改用 *_base64 参数直接传文件。
调用所有工具都需要在请求头中携带 Authorization: Bearer <token>。
""".strip()


class TokenAuthMiddleware:
    """校验 Bearer Token，并限制请求体大小。"""

    def __init__(
        self,
        app: Any,
        *,
        token: str,
        max_body_bytes: int,
    ) -> None:
        self.app = app
        self.token = token
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        headers = Headers(scope=scope)
        content_length = headers.get("content-length")
        if content_length:
            try:
                length = int(content_length)
            except ValueError:
                await self._send_error(
                    scope, receive, send, 400, "Content-Length 不合法。",
                    "invalid_request",
                )
                return
            if length > self.max_body_bytes:
                await self._send_error(
                    scope,
                    receive,
                    send,
                    413,
                    f"请求体过大，最多 {self.max_body_bytes // (1024 * 1024)} MB。",
                    "payload_too_large",
                )
                return

        if path.rstrip("/") in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return

        supplied = self._token_from_headers(headers)
        if not supplied or not hmac.compare_digest(
            supplied.encode("utf-8"), self.token.encode("utf-8")
        ):
            await self._send_error(
                scope,
                receive,
                send,
                401,
                "缺少或错误的 MCP Token。请在请求头中携带 "
                "Authorization: Bearer <token> 或 X-MCP-Token。",
                "unauthorized",
                extra_headers={"WWW-Authenticate": 'Bearer realm="robodocs-mcp"'},
            )
            return

        await self.app(scope, receive, send)

    @staticmethod
    def _token_from_headers(headers: Headers) -> str:
        authorization = headers.get("authorization", "").strip()
        if authorization.lower().startswith("bearer "):
            return authorization[7:].strip()
        return headers.get("x-mcp-token", "").strip()

    @staticmethod
    async def _send_error(
        scope: Any,
        receive: Any,
        send: Any,
        status_code: int,
        message: str,
        code: str,
        *,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        response = JSONResponse(
            status_code=status_code,
            content=error_payload(message, code),
            headers=extra_headers,
        )
        await response(scope, receive, send)


def _max_body_bytes(rag_module: Any) -> int:
    max_file = int(
        getattr(importers_module, "MAX_FILE_BYTES", 20 * 1024 * 1024)
    )
    # Base64 膨胀约 4/3，再为 JSON 字段留 2 MB。
    return max_file * 4 // 3 + 2 * 1024 * 1024


def _error_response(exc: ApiError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(exc.message, exc.code),
    )


async def _json_payload(request: Request) -> Dict[str, Any]:
    body = await request.body()
    if not body:
        return {}
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiError(
            400, f"请求体不是合法 JSON：{exc}", code="invalid_request"
        ) from exc
    if not isinstance(payload, dict):
        raise ApiError(
            400, "请求体必须是 JSON 对象。", code="invalid_request"
        )
    return payload


def _rest_handler(rag_module: Any, runner: Any, keys: Optional[List[str]] = None):
    """把同步能力包装成带统一错误处理的 REST 处理函数。"""

    async def handler(request: Request) -> Response:
        try:
            payload = await _json_payload(request)
            kwargs = (
                {
                    key: payload[key]
                    for key in keys
                    if key in payload and payload[key] is not None
                }
                if keys is not None
                else payload
            )
            result = await run_in_threadpool(runner, rag_module, **kwargs)
            return JSONResponse(result)
        except ApiError as exc:
            return _error_response(exc)
        except ValueError as exc:
            return _error_response(
                ApiError(400, str(exc), code="invalid_request")
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "MCP REST 接口异常",
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            return _error_response(
                ApiError(500, f"服务内部错误：{exc}", code="internal_error")
            )

    return handler


def build_mcp_server(
    rag_module: Any,
    *,
    host: str = "127.0.0.1",
    port: int = 61122,
    allowed_hosts: Optional[Sequence[str]] = None,
    allowed_origins: Optional[Sequence[str]] = None,
) -> FastMCP:
    """创建注册了六个工具和 REST 路由的 FastMCP 服务。"""
    features.configure(rag_module)

    # 显式传入 TransportSecuritySettings：FastMCP 只在 host 为回环地址时
    # 自动开启 DNS-rebinding 防护，依赖这个隐式行为容易在反向代理场景
    # 被 Host 校验挡成 421。这里固定开启，并把白名单变成可配置项。
    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(allowed_hosts or DEFAULT_ALLOWED_HOSTS),
        allowed_origins=list(allowed_origins or []),
    )

    server = FastMCP(
        name=SERVICE_NAME,
        instructions=MCP_INSTRUCTIONS,
        host=host,
        port=port,
        streamable_http_path="/mcp",
        log_level="INFO",
        transport_security=transport_security,
    )

    @server.tool(
        name="ocr_image",
        title="图片文字识别",
        description=(
            "识别单张图片中的文字，返回原始识别文本和页块信息。"
            "image_id 和 image_base64 二选一。"
        ),
    )
    async def ocr_image_tool(
        image_id: Annotated[
            Optional[str], "知识库/导入目录中的图片相对路径"
        ] = None,
        image_base64: Annotated[
            Optional[str], "图片的 Base64 数据，可带 data: 前缀"
        ] = None,
        filename: Annotated[
            Optional[str], "Base64 数据对应的文件名，用于判断格式"
        ] = None,
        model: Annotated[
            Optional[str], "OCR 模型名，默认使用 [ocr] primary_model"
        ] = None,
    ) -> Dict[str, Any]:
        return await run_in_threadpool(
            features.ocr_image,
            rag_module,
            image_id=image_id,
            image_base64=image_base64,
            filename=filename,
            model=model,
        )

    @server.tool(
        name="parse_document",
        title="文档解析",
        description=(
            "解析 PDF、图片、DOCX 或文本文件，按页返回文本和 Markdown。"
            "pages 支持 '1-3,5' 形式的页码范围；扫描版 PDF 可设置 ocr_mode。"
        ),
    )
    async def parse_document_tool(
        file_id: Annotated[
            Optional[str], "知识库/导入目录中的文件相对路径"
        ] = None,
        file_base64: Annotated[
            Optional[str], "文件的 Base64 数据，可带 data: 前缀"
        ] = None,
        filename: Annotated[
            Optional[str], "Base64 数据对应的文件名，用于判断格式"
        ] = None,
        pages: Annotated[
            Optional[Any], "页码选择，例如 '1-3,5'"
        ] = None,
        ocr_mode: Annotated[
            Optional[str], "OCR 模式：off/auto/ocr/compare，默认 off"
        ] = None,
        ocr_pages: Annotated[
            Optional[Any], "需要 OCR 的页码，例如 '2,5-7'"
        ] = None,
    ) -> Dict[str, Any]:
        return await run_in_threadpool(
            features.parse_document,
            rag_module,
            file_id=file_id,
            file_base64=file_base64,
            filename=filename,
            pages=pages,
            ocr_mode=ocr_mode,
            ocr_pages=ocr_pages,
        )

    @server.tool(
        name="extract_fields",
        title="字段抽取",
        description=(
            "按 JSON Schema 从文本或文档中抽取字段，返回字段 JSON 和原文依据。"
            "text 和 document_id 二选一。"
        ),
    )
    async def extract_fields_tool(
        schema: Annotated[Dict[str, Any], "目标字段的 JSON Schema"],
        text: Annotated[Optional[str], "待抽取的文本"] = None,
        document_id: Annotated[
            Optional[str], "知识库/导入目录中的文档路径"
        ] = None,
        pages: Annotated[
            Optional[Any], "文档页码选择，例如 '1-3'"
        ] = None,
        instructions: Annotated[
            str, "额外的抽取要求"
        ] = "",
        ocr_mode: Annotated[
            Optional[str], "文档 OCR 模式，默认 off"
        ] = None,
    ) -> Dict[str, Any]:
        return await run_in_threadpool(
            features.extract_fields,
            rag_module,
            schema=schema,
            text=text,
            document_id=document_id,
            pages=pages,
            instructions=instructions,
            ocr_mode=ocr_mode,
        )

    @server.tool(
        name="summarize_text",
        title="文本摘要",
        description=(
            "生成文本或文档的摘要和要点。text 和 document_id 二选一，"
            "可用 requirements 指定摘要关注点。"
        ),
    )
    async def summarize_text_tool(
        text: Annotated[Optional[str], "待摘要的文本"] = None,
        document_id: Annotated[
            Optional[str], "知识库/导入目录中的文档路径"
        ] = None,
        pages: Annotated[
            Optional[Any], "文档页码选择，例如 '1-3'"
        ] = None,
        requirements: Annotated[
            str, "摘要要求，例如面向维护人员、保留参数表"
        ] = "",
        language: Annotated[str, "输出语言，默认 zh"] = "zh",
        max_points: Annotated[int, "要点数量，1-20，默认 5"] = 5,
        ocr_mode: Annotated[
            Optional[str], "文档 OCR 模式，默认 off"
        ] = None,
    ) -> Dict[str, Any]:
        return await run_in_threadpool(
            features.summarize_text,
            rag_module,
            text=text,
            document_id=document_id,
            pages=pages,
            requirements=requirements,
            language=language,
            max_points=max_points,
            ocr_mode=ocr_mode,
        )

    @server.tool(
        name="classify_text",
        title="文本分类",
        description=(
            "把文本归入允许类别，返回类别、置信度和判断依据。"
            "categories 不传时使用项目内置的机器人资料分类。"
        ),
    )
    async def classify_text_tool(
        text: Annotated[Optional[str], "待分类的文本"] = None,
        document_id: Annotated[
            Optional[str], "知识库/导入目录中的文档路径"
        ] = None,
        pages: Annotated[
            Optional[Any], "文档页码选择"
        ] = None,
        categories: Annotated[
            Optional[List[Any]],
            "允许类别，字符串数组或 {name,label,description} 数组",
        ] = None,
        title: Annotated[str, "文本标题（可选）"] = "",
        ocr_mode: Annotated[
            Optional[str], "文档 OCR 模式，默认 off"
        ] = None,
    ) -> Dict[str, Any]:
        return await run_in_threadpool(
            features.classify_text,
            rag_module,
            text=text,
            document_id=document_id,
            pages=pages,
            categories=categories,
            title=title,
            ocr_mode=ocr_mode,
        )

    @server.tool(
        name="search_knowledge",
        title="知识库搜索",
        description=(
            "检索本地知识库，返回原文片段、来源和相似度。"
            "filters 支持 source/path_prefix/category/status/"
            "tags/tags_any/title_contains。"
        ),
    )
    async def search_knowledge_tool(
        question: Annotated[str, "检索问题或查询语句"],
        knowledge_base_id: Annotated[
            Optional[str], "知识库 ID，默认使用当前配置的知识库"
        ] = None,
        top_k: Annotated[int, "返回片段数，1-20，默认 5"] = 5,
        filters: Annotated[
            Optional[Dict[str, Any]], "元数据过滤条件"
        ] = None,
    ) -> Dict[str, Any]:
        return await run_in_threadpool(
            features.search_knowledge,
            rag_module,
            question=question,
            knowledge_base_id=knowledge_base_id,
            top_k=top_k,
            filters=filters,
        )

    @server.resource(
        "robodocs://knowledge-bases",
        name="knowledge_bases",
        title="可用知识库",
        description="当前 MCP 服务可以检索的知识库列表。",
        mime_type="application/json",
    )
    async def knowledge_bases_resource() -> str:
        payload = await run_in_threadpool(
            features.knowledge_bases, rag_module
        )
        return json.dumps(payload, ensure_ascii=False)

    rest_routes = [
        (
            "/ocr/image",
            features.ocr_image,
            ["image_id", "image_base64", "filename", "model"],
        ),
        (
            "/documents/parse",
            features.parse_document,
            [
                "file_id",
                "file_base64",
                "filename",
                "pages",
                "ocr_mode",
                "ocr_pages",
            ],
        ),
        (
            "/documents/extract",
            features.extract_fields,
            [
                "schema",
                "text",
                "document_id",
                "pages",
                "instructions",
                "ocr_mode",
            ],
        ),
        (
            "/text/summarize",
            features.summarize_text,
            [
                "text",
                "document_id",
                "pages",
                "requirements",
                "language",
                "max_points",
                "ocr_mode",
            ],
        ),
        (
            "/text/classify",
            features.classify_text,
            [
                "text",
                "document_id",
                "pages",
                "categories",
                "title",
                "ocr_mode",
            ],
        ),
        (
            "/knowledge/search",
            features.search_knowledge,
            ["question", "knowledge_base_id", "top_k", "filters"],
        ),
    ]
    for path, runner, keys in rest_routes:
        server.custom_route(path, methods=["POST"])(
            _rest_handler(rag_module, runner, keys)
        )

    @server.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> Response:
        return JSONResponse(
            {
                "ok": True,
                "service": SERVICE_NAME,
                "version": SERVICE_VERSION,
                "auth": "bearer",
                "transport": "streamable-http",
                "mcp_path": "/mcp",
                "tools": TOOL_NAMES,
                "rest": [
                    "/ocr/image",
                    "/documents/parse",
                    "/documents/extract",
                    "/text/summarize",
                    "/text/classify",
                    "/knowledge/search",
                ],
            }
        )

    return server


def create_mcp_app(
    rag_module: Any,
    *,
    token: str,
    host: str = "127.0.0.1",
    port: int = 61122,
    max_body_bytes: Optional[int] = None,
    allowed_hosts: Optional[Sequence[str]] = None,
    allowed_origins: Optional[Sequence[str]] = None,
) -> Starlette:
    """创建带 Token 鉴权的 Starlette 应用。"""
    clean_token = str(token or "").strip()
    if not clean_token:
        raise ValueError(
            "MCP Token 不能为空：请在 [mcp] token 或环境变量 MCP_TOKEN 中配置。"
        )
    server = build_mcp_server(
        rag_module,
        host=host,
        port=port,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )
    app = server.streamable_http_app()
    app.add_middleware(
        TokenAuthMiddleware,
        token=clean_token,
        max_body_bytes=max_body_bytes or _max_body_bytes(rag_module),
    )
    return app
