"""启动 RoboDocs Lab MCP 服务。

用法：

    uv run python -m backend.mcp_service
    ./run.sh mcp

默认读取 config.toml 的 [mcp] 配置；Token 也可以通过环境变量 MCP_TOKEN
或命令行 --token 提供。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Sequence

from backend.mcp_service.server import create_mcp_app


def load_rag_module():
    from src import rag

    return rag


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="RoboDocs Lab MCP 服务（Streamable HTTP）"
    )
    parser.add_argument(
        "--host",
        default=None,
        help="监听地址，默认读取 config.toml 的 [mcp] host",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="监听端口，默认读取 config.toml 的 [mcp] port",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="调用 Token；默认读取 [mcp] token 或 MCP_TOKEN",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="TOML 配置文件路径，默认使用仓库根目录的 config.toml",
    )
    args = parser.parse_args(argv)

    module = load_rag_module()
    try:
        settings = module.load_settings(args.config)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 1
    module.apply_settings(settings)

    if not settings.mcp_enabled:
        print(
            "[mcp] enabled = false，MCP 服务未启动。"
            "请在配置中启用后重试。",
            file=sys.stderr,
        )
        return 2

    token = str(args.token or settings.mcp_token or "").strip()
    if not token:
        print(
            "MCP Token 未配置。请在 config.toml 的 [mcp] 段设置 token，"
            "或设置环境变量 MCP_TOKEN。",
            file=sys.stderr,
        )
        return 2

    host = args.host or settings.mcp_host
    port = settings.mcp_port if args.port is None else args.port
    if not 1 <= port <= 65535:
        print(f"端口不合法：{port}", file=sys.stderr)
        return 2

    try:
        app = create_mcp_app(
            module,
            token=token,
            host=host,
            port=port,
            allowed_hosts=settings.mcp_allowed_hosts,
            allowed_origins=settings.mcp_allowed_origins,
        )
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    shown = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    base = f"http://{shown}:{port}"
    print(f"MCP 服务已启动：{base}/mcp")
    print(f"健康检查：{base}/health")
    print(f"REST 接口：{base}/knowledge/search 等")
    print("鉴权：Authorization: Bearer <token> 或 X-MCP-Token: <token>")
    print("按 Ctrl+C 停止。")

    import uvicorn

    try:
        uvicorn.run(app, host=host, port=port, log_level="info")
    except KeyboardInterrupt:
        print("\n正在停止 MCP 服务…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
