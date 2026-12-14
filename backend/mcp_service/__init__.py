"""RoboDocs Lab MCP 服务。

把文档解析、OCR、字段抽取、摘要、分类和知识库检索包装成：

- MCP Streamable HTTP 工具（``/mcp``，默认端口 61122）；
- 同一端口上的 REST 接口（``/ocr/image`` 等）。

所有能力调用都需要在请求头中携带配置的 Token。
"""

from .server import build_mcp_server, create_mcp_app

__all__ = ["build_mcp_server", "create_mcp_app"]
