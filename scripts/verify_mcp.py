#!/usr/bin/env python3
"""验证 RoboDocs Lab MCP 服务是否正常。

会真实连接一个正在运行的 MCP 服务，完成：

1. 读取 Token；
2. MCP initialize；
3. tools/list 与工具名称检查；
4. 读取 robodocs://knowledge-bases 资源；
5. 调用 parse_document 解析一个内置文本；
6. 调用 search_knowledge（索引未就绪时只告警）；
7. 可选：调用 LLM 工具、OCR 工具、HTTP 健康检查。

用法：

    # 本机默认地址
    uv run python scripts/verify_mcp.py --token '<token>'

    # 读取 /etc/robodocs-lab/mcp.env 或 config.toml
    sudo uv run python scripts/verify_mcp.py

    # 经 Nginx 的 HTTPS 地址
    uv run python scripts/verify_mcp.py \
      --url https://docs.example.com/mcp \
      --rest-base https://docs.example.com/mcp-api \
      --token '<token>'

    # 额外测试对话模型
    uv run python scripts/verify_mcp.py --with-llm

退出码：0 表示关键检查通过；1 表示有失败项（或 --strict 下有告警）。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import AnyUrl

EXPECTED_TOOLS = {
    "ocr_image",
    "parse_document",
    "extract_fields",
    "summarize_text",
    "classify_text",
    "search_knowledge",
}
KB_RESOURCE = "robodocs://knowledge-bases"


class Reporter:
    def __init__(self, *, strict: bool, as_json: bool) -> None:
        self.strict = strict
        self.as_json = as_json
        self.checks: List[Dict[str, str]] = []

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.checks.append({"name": name, "status": status, "detail": detail})
        if not self.as_json:
            print(f"[{status}] {name}" + (f"：{detail}" if detail else ""))

    def ok(self, name: str, detail: str = "") -> None:
        self.add(name, "OK", detail)

    def warn(self, name: str, detail: str = "") -> None:
        self.add(name, "WARN", detail)

    def fail(self, name: str, detail: str = "") -> None:
        self.add(name, "FAIL", detail)

    def skip(self, name: str, detail: str = "") -> None:
        self.add(name, "SKIP", detail)

    @property
    def failed(self) -> bool:
        if any(item["status"] == "FAIL" for item in self.checks):
            return True
        return self.strict and any(
            item["status"] == "WARN" for item in self.checks
        )


def load_token(args: argparse.Namespace) -> tuple[str, str]:
    if args.token:
        return args.token.strip(), "--token"

    env_token = os.getenv("MCP_TOKEN", "").strip()
    if env_token:
        return env_token, "环境变量 MCP_TOKEN"

    paths: List[Path] = []
    if args.token_file:
        paths.append(Path(args.token_file).expanduser())
    paths.append(Path("/etc/robodocs-lab/mcp.env"))
    paths.append(Path(args.config).expanduser() if args.config else Path("config.toml"))

    for path in paths:
        try:
            if not path.is_file():
                continue
            if path.suffix.lower() == ".toml":
                data = tomllib.loads(path.read_text(encoding="utf-8"))
                token = str((data.get("mcp") or {}).get("token") or "").strip()
                if token:
                    return token, str(path)
                continue

            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key.strip() == "MCP_TOKEN":
                    token = value.strip().strip("'\"")
                    if token:
                        return token, str(path)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue

    return "", ""


def normalize_mcp_url(url: str) -> str:
    value = url.strip().rstrip("/")
    if not value:
        return "http://127.0.0.1:61122/mcp"
    if value.endswith("/mcp"):
        return value
    return value + "/mcp"


def default_rest_base(mcp_url: str) -> str:
    parsed = urlsplit(mcp_url)
    if parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def tool_text(result: Any) -> str:
    parts: List[str] = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(str(text))
    return "\n".join(parts)


def parse_tool_json(result: Any) -> Dict[str, Any]:
    text = tool_text(result)
    if not text:
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def is_tool_error(result: Any) -> bool:
    return bool(getattr(result, "isError", False))


def format_exception(exc: BaseException) -> str:
    """展开 anyio/TaskGroup 的 ExceptionGroup，输出真正的失败原因。"""
    children = getattr(exc, "exceptions", None)
    if children:
        parts = [format_exception(child) for child in children]
        return "; ".join(part for part in parts if part)
    message = str(exc).strip()
    name = exc.__class__.__name__
    return f"{name}: {message}" if message and message != name else name


async def call_tool_checked(
    session: ClientSession,
    reporter: Reporter,
    name: str,
    arguments: Dict[str, Any],
    *,
    missing_index_is_warning: bool = False,
) -> Optional[Dict[str, Any]]:
    try:
        result = await session.call_tool(name, arguments)
    except Exception as exc:  # noqa: BLE001
        message = format_exception(exc)
        if missing_index_is_warning:
            reporter.warn(name, message)
        else:
            reporter.fail(name, message)
        return None

    if is_tool_error(result):
        message = tool_text(result).strip() or "工具返回 isError=true"
        if missing_index_is_warning:
            reporter.warn(name, message[:500])
        else:
            reporter.fail(name, message[:500])
        return None

    payload = parse_tool_json(result)
    reporter.ok(name)
    return payload


async def check_health(
    reporter: Reporter,
    rest_base: str,
    *,
    insecure: bool,
    timeout: float,
) -> bool:
    if not rest_base:
        reporter.skip(
            "HTTP 健康检查",
            "非本机地址未提供 --rest-base；MCP initialize 已可证明服务可达",
        )
        return True

    url = rest_base.rstrip("/") + "/health"
    try:
        async with httpx.AsyncClient(
            verify=not insecure, timeout=timeout
        ) as client:
            response = await client.get(url)
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:  # noqa: BLE001
        reporter.warn("HTTP 健康检查", f"{url}：{exc}")
        return False

    if not isinstance(payload, dict) or not payload.get("ok"):
        reporter.warn("HTTP 健康检查", f"{url} 返回 ok=false")
        return True
    service = str(payload.get("service") or "")
    if service and service != "robodocs-lab-mcp":
        reporter.warn("HTTP 健康检查", f"服务名不是 robodocs-lab-mcp：{service}")
    else:
        reporter.ok("HTTP 健康检查", url)
    return True


async def run_checks(args: argparse.Namespace, reporter: Reporter) -> int:
    mcp_url = normalize_mcp_url(args.url)
    rest_base = args.rest_base or default_rest_base(mcp_url)

    token, token_source = load_token(args)
    if not token:
        reporter.fail(
            "读取 MCP Token",
            "未找到 Token。使用 --token、MCP_TOKEN、--token-file、"
            "/etc/robodocs-lab/mcp.env 或 config.toml 的 [mcp] token。",
        )
        return 1
    reporter.ok("读取 MCP Token", token_source)

    if not await check_health(
        reporter,
        rest_base,
        insecure=args.insecure,
        timeout=args.timeout,
    ):
        reporter.skip(
            "HTTP 健康检查继续",
            "健康检查失败不阻止 MCP initialize 验证",
        )

    headers = {"Authorization": f"Bearer {token}"}
    timeout = httpx.Timeout(args.timeout)
    try:
        async with httpx.AsyncClient(
            headers=headers,
            verify=not args.insecure,
            timeout=timeout,
        ) as http_client:
            async with streamable_http_client(
                mcp_url, http_client=http_client
            ) as (read_stream, write_stream, _):
                async with ClientSession(read_stream, write_stream) as session:
                    init = await session.initialize()
                    server = init.serverInfo
                    reporter.ok(
                        "MCP initialize",
                        f"{server.name} {server.version} / "
                        f"protocol {init.protocolVersion}",
                    )

                    tools = await session.list_tools()
                    names = {tool.name for tool in tools.tools}
                    missing = EXPECTED_TOOLS - names
                    if missing:
                        reporter.fail(
                            "tools/list",
                            "缺少工具：" + ", ".join(sorted(missing)),
                        )
                    else:
                        reporter.ok(
                            "tools/list",
                            ", ".join(sorted(names)),
                        )

                    try:
                        resources = await session.list_resources()
                        uris = {str(item.uri) for item in resources.resources}
                        if KB_RESOURCE not in uris:
                            reporter.warn(
                                "resources/list",
                                f"未找到 {KB_RESOURCE}",
                            )
                        else:
                            reporter.ok("resources/list", KB_RESOURCE)
                    except Exception as exc:  # noqa: BLE001
                        reporter.warn("resources/list", str(exc))

                    try:
                        resource = await session.read_resource(
                            AnyUrl(KB_RESOURCE)
                        )
                        text = ""
                        for content in resource.contents:
                            text = str(getattr(content, "text", "") or "")
                            if text:
                                break
                        data = json.loads(text) if text else {}
                        if not isinstance(data.get("knowledge_bases"), list):
                            reporter.fail(
                                "resources/read",
                                "返回内容缺少 knowledge_bases",
                            )
                        else:
                            reporter.ok(
                                "resources/read",
                                f"{len(data['knowledge_bases'])} 个知识库",
                            )
                    except Exception as exc:  # noqa: BLE001
                        reporter.fail("resources/read", str(exc))

                    selfcheck = "RoboDocs MCP 自检文档\n波特率 115200\n"
                    parsed = await call_tool_checked(
                        session,
                        reporter,
                        "parse_document",
                        {
                            "file_base64": base64.b64encode(
                                selfcheck.encode("utf-8")
                            ).decode(),
                            "filename": "mcp-selfcheck.txt",
                        },
                    )
                    if parsed is not None:
                        markdown = str(parsed.get("markdown") or "")
                        if "115200" in markdown:
                            reporter.ok("parse_document 内容", "解析结果包含测试文本")
                        else:
                            reporter.fail(
                                "parse_document 内容",
                                "解析结果缺少测试文本",
                            )

                    search = await call_tool_checked(
                        session,
                        reporter,
                        "search_knowledge",
                        {"question": args.question, "top_k": 3},
                        missing_index_is_warning=True,
                    )
                    if search is not None:
                        if search.get("no_result"):
                            reporter.warn(
                                "search_knowledge 结果",
                                "服务正常，但知识库没有命中；可能需要先建立索引或导入文档",
                            )
                        else:
                            reporter.ok(
                                "search_knowledge 结果",
                                f"{len(search.get('results') or [])} 条片段",
                            )

                    if args.with_llm:
                        summary = await call_tool_checked(
                            session,
                            reporter,
                            "summarize_text",
                            {
                                "text": (
                                    "RFID 读写器默认波特率为 115200，"
                                    "工作频率 13.56 MHz。"
                                ),
                                "max_points": 2,
                            },
                            missing_index_is_warning=True,
                        )
                        if summary is not None:
                            reporter.ok(
                                "summarize_text 内容",
                                str(summary.get("summary") or "")[:80],
                            )

                        extracted = await call_tool_checked(
                            session,
                            reporter,
                            "extract_fields",
                            {
                                "text": "型号 R-200，波特率 115200。",
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "model": {"type": "string"},
                                        "baud": {"type": "integer"},
                                    },
                                },
                            },
                            missing_index_is_warning=True,
                        )
                        if extracted is not None:
                            reporter.ok(
                                "extract_fields 内容",
                                str(extracted.get("fields") or {}),
                            )

                        classified = await call_tool_checked(
                            session,
                            reporter,
                            "classify_text",
                            {
                                "text": "寄存器地址 0x10 保存设备地址。",
                                "categories": ["设备手册", "通信协议", "故障排查"],
                            },
                            missing_index_is_warning=True,
                        )
                        if classified is not None:
                            reporter.ok(
                                "classify_text 内容",
                                str(classified.get("category") or ""),
                            )

                    if args.ocr_image:
                        image_path = Path(args.ocr_image).expanduser()
                        try:
                            data = image_path.read_bytes()
                        except OSError as exc:
                            reporter.fail("ocr_image", f"读取图片失败：{exc}")
                        else:
                            ocr = await call_tool_checked(
                                session,
                                reporter,
                                "ocr_image",
                                {
                                    "image_base64": base64.b64encode(data).decode(),
                                    "filename": image_path.name,
                                },
                                missing_index_is_warning=True,
                            )
                            if ocr is not None:
                                reporter.ok(
                                    "ocr_image 内容",
                                    f"{len(str(ocr.get('text') or ''))} 字符",
                                )
    except Exception as exc:  # noqa: BLE001
        reporter.fail("MCP 连接", format_exception(exc))
        if not args.as_json:
            print(
                "\n提示：检查服务是否启动、URL 是否为 /mcp、Token 是否正确；"
                "HTTPS 自签名证书可加 --insecure。",
                file=sys.stderr,
            )

    return 1 if reporter.failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="验证 RoboDocs Lab MCP 服务是否可运行"
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:61122/mcp",
        help="MCP 地址，默认 http://127.0.0.1:61122/mcp",
    )
    parser.add_argument(
        "--rest-base",
        default="",
        help="REST 基地址，用于 /health，例如 https://host/mcp-api",
    )
    parser.add_argument("--token", default="", help="MCP Token")
    parser.add_argument(
        "--token-file",
        default="",
        help="包含 MCP_TOKEN=... 的文件",
    )
    parser.add_argument(
        "--config",
        default="",
        help="从指定 config.toml 的 [mcp] token 读取 Token",
    )
    parser.add_argument(
        "--question",
        default="RFID",
        help="search_knowledge 使用的测试问题，默认 RFID",
    )
    parser.add_argument(
        "--with-llm",
        action="store_true",
        help="额外测试 summarize_text / extract_fields / classify_text",
    )
    parser.add_argument(
        "--ocr-image",
        default="",
        help="额外测试 ocr_image，传入本地图片路径",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="跳过 HTTPS 证书校验（自签名证书）",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="HTTP 超时秒数，默认 120",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="把 WARN 也视为失败",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="输出 JSON 结果",
    )
    return parser


async def amain(args: argparse.Namespace) -> int:
    reporter = Reporter(strict=args.strict, as_json=args.as_json)
    code = await run_checks(args, reporter)

    if args.as_json:
        print(
            json.dumps(
                {
                    "ok": code == 0,
                    "url": normalize_mcp_url(args.url),
                    "checks": reporter.checks,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return code

    failed = sum(1 for item in reporter.checks if item["status"] == "FAIL")
    warned = sum(1 for item in reporter.checks if item["status"] == "WARN")
    print()
    if code == 0:
        print(f"结果：通过（{len(reporter.checks)} 项检查，{warned} 个告警）")
    else:
        print(
            f"结果：失败（{failed} 个失败，{warned} 个告警，"
            f"共 {len(reporter.checks)} 项检查）"
        )
    return code


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return anyio.run(amain, args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
