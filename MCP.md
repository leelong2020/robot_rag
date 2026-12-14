# RoboDocs Lab MCP 配置与使用说明（Agent 版）

本文件面向需要调用 RoboDocs Lab MCP 服务的 AI Agent。它描述连接方式、鉴权、
工具契约、文件参数规则、输出结构和错误处理。

权威的工具参数以运行时 `tools/list` 返回的 JSON Schema 为准；本文件是稳定、
可快速阅读的摘要与行为约定。

---

## 1. Agent 快速结论

- 传输协议：**MCP Streamable HTTP**
- 默认地址：`http://127.0.0.1:61122/mcp`
- 鉴权：必须携带 `Authorization: Bearer <token>` 或 `X-MCP-Token: <token>`
- 可用工具：`ocr_image`、`parse_document`、`extract_fields`、
  `summarize_text`、`classify_text`、`search_knowledge`
- 只读资源：`robodocs://knowledge-bases`
- 回答知识库问题前，优先调用 `search_knowledge`
- 引用知识库内容时，必须带上结果中的 `source` 和 `page_label` / `start_line`
- `no_result: true` 表示知识库没有命中，不要编造答案
- 不确定工具参数时，先调用 `tools/list`，不要猜测

---

## 2. 连接参数

| 项目 | 值 |
|---|---|
| 本机 MCP URL | `http://127.0.0.1:61122/mcp` |
| 经 Nginx 的 MCP URL | `https://<服务器地址>/mcp` |
| 本机 REST 基础地址 | `http://127.0.0.1:61122` |
| 经 Nginx 的 REST 基地址 | `https://<服务器地址>/mcp-api` |
| 健康检查 | `GET /health`（无需 Token） |
| 鉴权头 | `Authorization: Bearer <token>` |
| 备用鉴权头 | `X-MCP-Token: <token>` |

Token 来源，按优先级：

1. 环境变量 `MCP_TOKEN`
2. 部署环境的 `/etc/robodocs-lab/mcp.env`
3. `config.toml` 的 `[mcp] token`

读取部署环境的 Token：

```bash
export MCP_TOKEN="$(sudo grep '^MCP_TOKEN=' /etc/robodocs-lab/mcp.env | cut -d= -f2-)"
```

不要把 Token 写入代码、日志、回答或提交记录。

---

## 3. 客户端配置示例

通用 Streamable HTTP 配置：

```json
{
  "mcpServers": {
    "robodocs-lab": {
      "type": "http",
      "url": "http://127.0.0.1:61122/mcp",
      "headers": {
        "Authorization": "Bearer <MCP_TOKEN>"
      }
    }
  }
}
```

说明：

- 不同客户端可能把 `type` 命名为 `http`、`streamable-http` 或 `remote`；
  以客户端文档为准。
- 多数客户端不会自动展开 `<MCP_TOKEN>`，请替换为真实 Token，或使用客户端
  支持的环境变量语法。
- 如果客户端位于另一台机器，请使用 Nginx 暴露的 HTTPS 地址，并确保客户端
  信任对应证书。

---

## 4. 文件 ID 规则

工具中的 `file_id`、`image_id`、`document_id` 都遵循同一套规则。

允许的来源目录：

1. 知识库目录：`paths.kb_dir`，默认 `rag_data/robot-ops-kb`
2. 原始导入目录：`import.original_dir`，默认 `storage/imports`
3. 上传任务目录：`import.ingest_dir`，默认 `storage/ingest`（保存 `uploads/{document_id}/source.pdf` 和逐页产物）

允许的写法：

```text
kb:04-protocols/rfid/index.md
imports:2026-11-09/abcd1234-manual.pdf
ingest:uploads/3f2a.../source.pdf
04-protocols/rfid/index.md
storage/ingest/uploads/3f2a.../source.pdf
```

路径限制：

- 只能是上述三个目录内的文件；
- 拒绝 `../` 目录穿越和目录外绝对路径；
- 不支持符号链接逃逸；
- 不允许读取项目中的其他文件。

也可以不用文件 ID，改用 Base64：

```text
file_base64 / image_base64
```

Base64 可带 `data:` 前缀。使用 Base64 时建议同时提供 `filename`，便于判断格式。

支持格式：

```text
PDF: .pdf
Word: .docx
文本: .txt .md .markdown .csv .log .py .service
图片: .png .jpg .jpeg .webp .bmp .gif .tif .tiff
```

---

## 5. 工具目录

| 工具 | 用途 | 主要输入 | 主要输出 |
|---|---|---|---|
| `ocr_image` | 单图 OCR | `image_id` / `image_base64` | `text`、`blocks` |
| `parse_document` | 文档解析 | `file_id` / `file_base64`、`pages` | `pages`、`markdown` |
| `extract_fields` | 按 Schema 抽字段 | `schema`、`text` / `document_id` | `fields`、`evidence` |
| `summarize_text` | 摘要与要点 | `text` / `document_id` | `summary`、`key_points` |
| `classify_text` | 受限类别分类 | `text` / `document_id`、`categories` | `category`、`confidence` |
| `search_knowledge` | 知识库检索 | `question`、`top_k`、`filters` | `results`、`no_result` |

---

## 6. 工具详细契约

### 6.1 `ocr_image`

识别单张图片中的文字。适合设备铭牌、截图、扫描页、接线图旁的文字。

输入：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `image_id` | string | 二选一 | 图片文件 ID |
| `image_base64` | string | 二选一 | 图片 Base64 |
| `filename` | string | 否 | Base64 文件名，用于判断格式 |
| `model` | string | 否 | OCR 模型，默认 `[ocr] primary_model` |

输出字段：

```json
{
  "text": "识别出的 Markdown 文本",
  "markdown": "同上",
  "model": "glm-ocr:latest",
  "page": 1,
  "page_count": 1,
  "blocks": [
    {
      "page": 1,
      "index": 1,
      "type": "page",
      "text": "识别文本",
      "bbox": null
    }
  ],
  "source": {
    "file_id": "imports:...",
    "filename": "page.png",
    "sha256": "...",
    "size": 12345
  },
  "truncated": false,
  "elapsed_ms": 1200
}
```

注意：

- 当前 OCR 引擎返回整页文本，`bbox` 通常为 `null`，不要把它当作坐标数据。
- OCR 可能误识别数字、型号、寄存器地址和单位，关键参数需要提示人工核对。

调用示例：

```json
{
  "image_id": "imports:2026-11-09/abcd1234-page.png"
}
```

---

### 6.2 `parse_document`

解析 PDF、图片、DOCX 或文本文件，返回分页文本和 Markdown。

输入：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `file_id` | string | 二选一 | 文件 ID |
| `file_base64` | string | 二选一 | 文件 Base64 |
| `filename` | string | 否 | Base64 文件名 |
| `pages` | string / int / array | 否 | 页码，例如 `"1-3,5"` |
| `ocr_mode` | string | 否 | `off` / `auto` / `ocr` / `compare`，默认 `off` |
| `ocr_pages` | string / int / array | 否 | 需要 OCR 的页码 |

`ocr_mode` 说明：

| 值 | 行为 |
|---|---|
| `off` | 只提取文字层；扫描版 PDF 可能没有文本 |
| `auto` | 有文字层直接提取，扫描页自动 OCR |
| `ocr` | 指定页逐页 OCR |
| `compare` | 指定页双 OCR 引擎对比 |

输出字段：

```json
{
  "file_id": "kb:04-protocols/rfid/index.md",
  "filename": "index.md",
  "title": "RFID 通信协议",
  "format": ".md",
  "extractor": "builtin",
  "page_count": 3,
  "selected_pages": [1, 2, 3],
  "pages": [
    {
      "page": 1,
      "text": "第一页文本",
      "method": "text",
      "model": "",
      "status": "succeeded",
      "error": ""
    }
  ],
  "markdown": "<!-- 第 1 页 -->\n...",
  "warnings": [],
  "ocr": {},
  "chars": 1234,
  "truncated": false,
  "source": {
    "file_id": "kb:...",
    "filename": "...",
    "sha256": "...",
    "size": 12345
  },
  "elapsed_ms": 80
}
```

图片输入时会走 OCR，输出包含 `text`、`model`、`blocks`、`page_count`、
`selected_pages` 和 `markdown`，不包含文档解析的 `pages` 列表。

调用示例：

```json
{
  "file_id": "kb:imports/2026-11-09/manual-abcd1234.md",
  "pages": "1-3,5"
}
```

扫描版 PDF：

```json
{
  "file_id": "imports:2026-11-09/abcd1234-scan.pdf",
  "pages": "1-10",
  "ocr_mode": "auto"
}
```

---

### 6.3 `extract_fields`

按 JSON Schema 从文本或文档中抽取字段，并返回原文依据。

输入：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `schema` | object | 是 | 目标字段的 JSON Schema |
| `text` | string | 二选一 | 直接提供文本 |
| `document_id` | string | 二选一 | 文件 ID，内部先解析文档 |
| `pages` | string / int / array | 否 | 文档页码范围 |
| `instructions` | string | 否 | 额外抽取要求 |
| `ocr_mode` | string | 否 | 文档 OCR 模式 |

输出字段：

```json
{
  "fields": {
    "model": "R-200",
    "baud": 115200
  },
  "evidence": [
    {
      "field": "model",
      "quote": "型号 R-200",
      "page": 1
    }
  ],
  "schema": { "...": "原样返回" },
  "source": {
    "type": "document",
    "file_id": "kb:...",
    "title": "...",
    "selected_pages": [1]
  },
  "model": "gemma4:12b",
  "input_chars": 1234,
  "truncated": false
}
```

约定：

- 找不到的字段应返回 `null`，不要自行补全。
- `evidence.quote` 应来自原文连续片段；`page` 可能为空。
- 返回结果受 `max_input_chars` 和 LLM 输入上限限制，检查 `truncated`。

调用示例：

```json
{
  "document_id": "kb:04-protocols/rfid/index.md",
  "pages": "1-3",
  "instructions": "保留型号、波特率和工作频率",
  "schema": {
    "type": "object",
    "properties": {
      "model": { "type": "string" },
      "baud": { "type": "integer" },
      "frequency": { "type": "string" }
    }
  }
}
```

---

### 6.4 `summarize_text`

生成摘要和要点。只依据输入原文，不补充外部知识。

输入：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `text` | string | 二选一 | 待摘要文本 |
| `document_id` | string | 二选一 | 文件 ID |
| `pages` | string / int / array | 否 | 文档页码范围 |
| `requirements` | string | 否 | 摘要关注点，例如“面向现场维护人员” |
| `language` | string | 否 | 默认 `zh` |
| `max_points` | int | 否 | 1–20，默认 5 |
| `ocr_mode` | string | 否 | 文档 OCR 模式 |

输出：

```json
{
  "summary": "摘要正文",
  "key_points": ["要点 1", "要点 2"],
  "source": { "type": "text" },
  "model": "gemma4:12b",
  "input_chars": 1234,
  "truncated": false
}
```

调用示例：

```json
{
  "document_id": "kb:05-troubleshooting/index.md",
  "requirements": "面向现场维护人员，保留错误码和操作步骤",
  "max_points": 6
}
```

---

### 6.5 `classify_text`

把文本归入允许类别，返回类别、置信度和判断依据。

输入：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `text` | string | 二选一 | 待分类文本 |
| `document_id` | string | 二选一 | 文件 ID |
| `pages` | string / int / array | 否 | 文档页码范围 |
| `categories` | array | 否 | 允许类别；不传使用项目内置分类 |
| `title` | string | 否 | 标题 |
| `ocr_mode` | string | 否 | 文档 OCR 模式 |

`categories` 支持两种形式：

```json
["设备手册", "通信协议", "故障排查"]
```

```json
[
  {
    "name": "hardware_manual",
    "label": "设备手册",
    "description": "接线、供电、接口、规格参数"
  },
  {
    "name": "troubleshooting",
    "label": "故障排查",
    "description": "故障现象、错误码、排查步骤"
  }
]
```

输出：

```json
{
  "category": "通信协议",
  "label": "通信协议",
  "confidence": 0.93,
  "rationale": "包含寄存器地址、Modbus RTU 和报文格式。",
  "categories": [
    { "name": "设备手册", "label": "设备手册", "description": "" }
  ],
  "source": { "type": "text" },
  "model": "gemma4:12b",
  "truncated": false
}
```

注意：

- `confidence` 只表示模型在该类别上的倾向，不代表事实正确性。
- `category` 一定来自调用方提供的类别集合。

---

### 6.6 `search_knowledge`

在本地知识库中检索原文片段。回答机器人手册、协议、故障记录问题时应优先使用。

输入：

| 参数 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `question` | string | 是 | 自然语言问题，最多 2000 字符 |
| `knowledge_base_id` | string | 否 | 知识库 ID，默认当前知识库 |
| `top_k` | int | 否 | 1–20，默认 5 |
| `filters` | object | 否 | 元数据过滤 |

`filters` 支持：

| 字段 | 类型 | 说明 |
|---|---|---|
| `source` | string | 精确匹配文件路径 |
| `path_prefix` | string | 文件路径前缀 |
| `category` | string | 文档分类 |
| `status` | string | `unmarked` / `draft` / `verified` |
| `tags` | string[] | 必须包含全部标签 |
| `tags_any` | string[] | 至少包含一个标签 |
| `title_contains` | string | 标题包含文本，忽略大小写 |

输出：

```json
{
  "question": "RFID 无法读卡如何排查",
  "knowledge_base": {
    "id": "robot-ops-kb",
    "path": "/opt/robodocs-lab/rag_data/robot-ops-kb"
  },
  "filters": { "tags_any": ["rfid"] },
  "results": [
    {
      "source": "05-troubleshooting/rfid.md",
      "title": "RFID 故障排查",
      "tags": ["rfid", "troubleshooting"],
      "start_line": 10,
      "end_line": 26,
      "page_start": 3,
      "page_end": 3,
      "page_label": "第 3 页",
      "status": "verified",
      "text": "原文片段……",
      "similarity": 0.91,
      "lexical_score": 0.72,
      "matched_terms": ["rfid", "读卡"],
      "rank": 1,
      "relevance": 0.91,
      "knowledge_base_id": "robot-ops-kb"
    }
  ],
  "no_result": false,
  "guidance": [],
  "timings": { "retrieve_ms": 45, "total_ms": 50 },
  "elapsed_ms": 50
}
```

调用示例：

```json
{
  "question": "RFID 无法读卡如何排查",
  "top_k": 5,
  "filters": {
    "tags_any": ["rfid", "troubleshooting"],
    "status": "verified"
  }
}
```

没有命中时：

```json
{
  "results": [],
  "no_result": true,
  "guidance": ["……"]
}
```

此时应明确告诉用户“知识库中没有找到依据”，不要根据常识补写现场操作步骤。

---

## 7. 只读资源

`robodocs://knowledge-bases` 返回当前知识库列表：

```json
{
  "knowledge_bases": [
    {
      "id": "robot-ops-kb",
      "name": "robot-ops-kb",
      "path": "/opt/robodocs-lab/rag_data/robot-ops-kb",
      "documents": 42,
      "default": true
    }
  ]
}
```

---

## 8. REST 备用接口

非 MCP 客户端可以使用同一端口上的 REST 接口。所有接口都需要相同 Token。

| REST 接口 | 对应工具 |
|---|---|
| `POST /ocr/image` | `ocr_image` |
| `POST /documents/parse` | `parse_document` |
| `POST /documents/extract` | `extract_fields` |
| `POST /text/summarize` | `summarize_text` |
| `POST /text/classify` | `classify_text` |
| `POST /knowledge/search` | `search_knowledge` |

经 Nginx 访问时加 `/mcp-api` 前缀：

```text
https://<服务器地址>/mcp-api/knowledge/search
```

示例：

```bash
curl -s -X POST http://127.0.0.1:61122/knowledge/search \
  -H "Authorization: Bearer $MCP_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"question":"RFID 无法读卡如何排查","top_k":5}'
```

---

## 9. 自检与调试

项目自带验证脚本，会真实连接 MCP 服务并检查初始化、工具列表、资源、
文档解析和知识库检索：

```bash
# 本机，从 config.toml 读取 Token
uv run python scripts/verify_mcp.py --config config.toml

# 本机，显式 Token
uv run python scripts/verify_mcp.py --token '<MCP_TOKEN>'

# 生产环境，经 Nginx
uv run python scripts/verify_mcp.py \
  --url https://docs.example.com/mcp \
  --rest-base https://docs.example.com/mcp-api \
  --token '<MCP_TOKEN>'

# 额外验证对话模型
uv run python scripts/verify_mcp.py --config config.toml --with-llm

# 额外验证 OCR
uv run python scripts/verify_mcp.py --config config.toml --ocr-image page.png

# JSON 输出，便于 Agent 或 CI 解析
uv run python scripts/verify_mcp.py --config config.toml --json
```

退出码：`0` 关键检查通过；`1` 有失败项。`--strict` 会把告警也视为失败。
索引未建立时，检索检查会显示 `WARN`，但服务本身仍可判定为可运行。

Python MCP 客户端自检：

```python
import asyncio

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def main():
    headers = {"Authorization": "Bearer <MCP_TOKEN>"}
    async with httpx.AsyncClient(headers=headers, timeout=60) as http:
        async with streamable_http_client(
            "http://127.0.0.1:61122/mcp", http_client=http
        ) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                print([tool.name for tool in tools.tools])
                result = await session.call_tool(
                    "search_knowledge",
                    {"question": "RFID 无法读卡", "top_k": 3},
                )
                print(result.content)


asyncio.run(main())
```

健康检查：

```bash
curl -s http://127.0.0.1:61122/health
```

返回示例：

```json
{
  "ok": true,
  "service": "robodocs-lab-mcp",
  "auth": "bearer",
  "transport": "streamable-http",
  "mcp_path": "/mcp",
  "tools": ["ocr_image", "parse_document", "extract_fields",
            "summarize_text", "classify_text", "search_knowledge"]
}
```

---

## 10. 错误与限制

### 常见错误

| HTTP / code | 含义 | 处理 |
|---|---|---|
| `401 unauthorized` | Token 缺失或错误 | 检查 Bearer / X-MCP-Token |
| `413 payload_too_large` | 文件或请求体过大 | 拆分文件或改用 file_id |
| `400 invalid_request` | 参数不合法 | 检查 JSON Schema、pages、top_k |
| `400 unsupported_format` | 文件格式不支持 | 转成支持的格式 |
| `404 file_not_found` | 文件 ID 不存在 | 检查路径和前缀 |
| `404 knowledge_base_not_found` | 知识库 ID 不存在 | 先读 `robodocs://knowledge-bases` |
| `503 chat_model_missing` | 未配置对话模型 | 配置 `[ollama] chat_model` |
| `503 ocr_unavailable` | Ollama 不可用 | 启动 Ollama |
| `503 ocr_model_missing` | OCR 模型不存在 | `ollama pull` 对应模型 |
| `502 chat_failed` | 模型调用失败 | 检查 Ollama 日志 |
| `400 empty_text` | 文档没有文本 | 扫描版 PDF 使用 `ocr_mode=auto` |

MCP 工具错误会作为工具调用错误返回；REST 错误返回：

```json
{"error": "错误说明", "code": "error_code"}
```

### 限制

| 限制 | 默认值 |
|---|---|
| 单文件大小 | 20 MB |
| MCP 请求体 | 约 28 MB（Base64 膨胀后） |
| 单次输入字符 | 60000 |
| 单次返回字符 | 200000 |
| 送入 LLM 的文本 | 24000 字符 |
| `search_knowledge.top_k` | 1–20 |
| `summarize_text.max_points` | 1–20 |
| `classify_text.categories` | 2–50 |
| PDF 页数 | 500 |
| 单次 OCR 页数 | 50 |
| 双 OCR 对比页数 | 10 |

结果中的 `truncated: true` 表示内容被截断，不要把截断后的内容当作完整文档。

---

## 11. Agent 行为规范

### 应该做

1. 不确定工具参数时，先调用 `tools/list`。
2. 回答知识库问题前，先调用 `search_knowledge`。
3. 引用结果时带上 `source`、`page_label`，必要时带 `start_line`。
4. 用户指定文件时，使用 `parse_document` / `extract_fields`，不要凭文件名猜测内容。
5. 扫描版 PDF 没有文本时，改用 `ocr_mode=auto`。
6. 对 OCR 结果中的数字、型号、单位、寄存器地址提示人工核对。
7. 区分“知识库没有命中”和“模型调用失败”。
8. 检查 `truncated`，必要时分页处理。

### 不应该做

1. 不要编造 `file_id` 或知识库路径。
2. 不要在 `no_result` 时补写现场操作步骤。
3. 不要把 `confidence` 当作事实正确率。
4. 不要把 OCR 的 `blocks[].bbox` 当作可靠坐标。
5. 不要在回答、日志或代码中暴露 MCP Token。
6. 不要用 `extract_fields` 抽取未在 Schema 中声明的字段。
7. 不要假设 HTTP 和 HTTPS 的 MCP 地址可以混用；以实际部署为准。

---

## 12. 启动与配置

本地开发：

```bash
# 先配置 config.toml 的 [mcp] token
./run.sh mcp
# 或
uv run python -m backend.mcp_service
```

生产部署：

```bash
sudo ./deploy/install.sh --server-name docs.example.com --build-index
```

部署后的 Token：

```bash
sudo grep '^MCP_TOKEN=' /etc/robodocs-lab/mcp.env
```

MCP 配置项：

```toml
[mcp]
enabled = true
host = "127.0.0.1"
port = 61122
token = ""
allowed_hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
allowed_origins = []
max_input_chars = 60000
max_result_chars = 200000
```

`allowed_hosts` 是 DNS-rebinding 防护的 Host 白名单，支持 `host:*`
后缀通配。经 Nginx 访问时，代理片段会把上游 `Host` 改写为
`127.0.0.1:<MCP_PORT>`，因此默认值即可；如果客户端绕过代理直连局域网
IP，需要追加对应的 `"<IP>:*"`。浏览器类客户端还会带 `Origin`，需在
`allowed_origins` 中显式列出。两者也可用 `MCP_ALLOWED_HOSTS` /
`MCP_ALLOWED_ORIGINS`（逗号分隔）覆盖。

Token 为空时服务拒绝启动。生产环境建议通过 `MCP_TOKEN` 环境变量注入，
不要把真实 Token 提交到仓库。

---

## 13. 安全边界

- Web 页面和 `/api` 没有登录与权限控制，只适合内网、VPN 或加额外认证网关。
- MCP 只有单一 Token，没有用户级权限和审计。
- Token 泄露等同于完整能力泄露。
- 文件读取被限制在知识库目录和原始导入目录内。
- 服务默认只监听 `127.0.0.1`，外部访问应经过 Nginx。
