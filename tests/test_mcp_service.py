"""MCP 服务测试：Token 鉴权、REST 接口、工具注册与六项能力。

不访问真实 Ollama：OCR 和对话模型调用都通过 mock 替换。
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend.mcp_service import features, llm
from backend.mcp_service.server import build_mcp_server, create_mcp_app
from src import ocr as ocr_module


class StubRag:
    """最小 Rag 桩，提供检索和路径配置。"""

    HOST = "http://127.0.0.1:11434"
    CHAT_MODEL = "stub-chat"
    EMBED_MODEL = "stub-embed"
    NO_RESULT_GUIDANCE = ["换个问法试试"]

    ALLOWED_SUFFIXES = {".md", ".txt", ".py", ".service"}
    IMPORT_ENABLED = True
    IMPORT_MAX_FILE_BYTES = 20 * 1024 * 1024
    IMPORT_MAX_FILES_PER_BATCH = 10
    IMPORT_MAX_BATCH_BYTES = 100 * 1024 * 1024
    IMPORT_MAX_PDF_PAGES = 500
    IMPORT_MAX_TEXT_CHARS = 2_000_000
    IMPORT_AUTO_REINDEX = False
    IMPORT_DEFAULT_STATUS = "unmarked"

    OCR_ENABLED = True
    OCR_MODE = "off"
    OCR_PRIMARY_MODEL = "stub-ocr"
    OCR_SECONDARY_MODEL = "stub-ocr-2"
    OCR_DPI = 150
    OCR_MIN_PAGE_CHARS = 40
    OCR_MAX_PAGES = 50
    OCR_MAX_COMPARE_PAGES = 10
    OCR_TIMEOUT_SECONDS = 10.0
    OCR_KEEP_ALIVE = "1m"

    CLASSIFY_ENABLED = True
    CLASSIFY_MODEL = "stub-classify"
    CLASSIFY_TIMEOUT_SECONDS = 10.0
    CLASSIFY_REQUIRE_CONFIRMATION = True

    MCP_MAX_INPUT_CHARS = 5000
    MCP_MAX_RESULT_CHARS = 20000

    def __init__(self, root: Path) -> None:
        self.KB_DIR = root / "kb"
        self.IMPORT_ORIGINAL_DIR = root / "imports"
        self.INDEX_DIR = root / "index"
        self.KB_DIR.mkdir(parents=True)
        self.IMPORT_ORIGINAL_DIR.mkdir(parents=True)
        (self.KB_DIR / "manual.md").write_text(
            "---\n"
            "title: RFID 读写器手册\n"
            "tags: [rfid, hardware]\n"
            "status: verified\n"
            "category: hardware_manual\n"
            "---\n\n"
            "# RFID 读写器手册\n\n"
            "工作频率 13.56 MHz，串口波特率 115200。\n",
            encoding="utf-8",
        )
        (self.KB_DIR / "protocol.md").write_text(
            "---\n"
            "title: RFID 通信协议\n"
            "tags: [rfid, protocol]\n"
            "status: draft\n"
            "category: communication_protocol\n"
            "---\n\n"
            "# 通信协议\n\n"
            "寄存器地址 0x10 保存设备地址。\n",
            encoding="utf-8",
        )

    def load_index(self):
        raise SystemExit("测试桩没有索引")

    def retrieve(self, question: str, top_k: int, timings=None):
        if timings is not None:
            timings["retrieve_ms"] = 1
        hits = [
            {
                "source": "manual.md",
                "text": "工作频率 13.56 MHz，串口波特率 115200。",
                "similarity": 0.91,
                "lexical_score": 0.8,
                "matched_terms": ["rfid"],
                "start_line": 8,
                "end_line": 8,
                "status": "verified",
            },
            {
                "source": "protocol.md",
                "text": "寄存器地址 0x10 保存设备地址。",
                "similarity": 0.83,
                "lexical_score": 0.7,
                "matched_terms": ["rfid"],
                "start_line": 8,
                "end_line": 8,
                "status": "draft",
            },
        ]
        return hits[:top_k]


def _initialize() -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    }


class McpServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.rag = StubRag(self.root)
        features.configure(self.rag)

    def tearDown(self) -> None:
        # 恢复项目真实配置，避免污染其他测试模块。
        features.configure(importlib.import_module("src.rag"))
        self.temp_dir.cleanup()

    def app(self, token: str = "test-token"):
        return create_mcp_app(
            self.rag,
            token=token,
            host="127.0.0.1",
            port=61122,
        )

    def test_health_is_public_and_lists_tools(self) -> None:
        with TestClient(self.app()) as client:
            response = client.get("/health")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mcp_path"], "/mcp")
        self.assertIn("search_knowledge", payload["tools"])

    def test_token_is_required(self) -> None:
        with TestClient(self.app()) as client:
            missing = client.post(
                "/knowledge/search", json={"question": "RFID"}
            )
            wrong = client.post(
                "/knowledge/search",
                json={"question": "RFID"},
                headers={"Authorization": "Bearer wrong"},
            )
            bearer = client.post(
                "/knowledge/search",
                json={"question": "RFID"},
                headers={"Authorization": "Bearer test-token"},
            )
            header = client.post(
                "/knowledge/search",
                json={"question": "RFID"},
                headers={"X-MCP-Token": "test-token"},
            )

        self.assertEqual(missing.status_code, 401)
        self.assertEqual(missing.json()["code"], "unauthorized")
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(bearer.status_code, 200)
        self.assertEqual(header.status_code, 200)

    def test_empty_token_refuses_to_start(self) -> None:
        with self.assertRaises(ValueError):
            create_mcp_app(self.rag, token="")

    def test_mcp_rejects_unlisted_host_header(self) -> None:
        """反向代理保留原始 Host 时，DNS-rebinding 防护应返回 421。"""
        headers = {
            "Authorization": "Bearer test-token",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Host": "192.0.2.10",
        }
        with TestClient(self.app()) as client:
            response = client.post("/mcp", headers=headers, json=_initialize())
        self.assertEqual(response.status_code, 421)

    def test_mcp_allows_proxy_rewritten_host(self) -> None:
        """Nginx 把 Host 改写为回环地址后应通过 Host 校验。"""
        headers = {
            "Authorization": "Bearer test-token",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Host": "127.0.0.1:61122",
        }
        with TestClient(self.app()) as client:
            response = client.post("/mcp", headers=headers, json=_initialize())
        self.assertNotEqual(response.status_code, 421)

    def test_mcp_allows_configured_lan_host(self) -> None:
        """allowed_hosts 显式包含局域网 IP 时，直连也应通过。"""
        headers = {
            "Authorization": "Bearer test-token",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Host": "192.0.2.10:80",
        }
        app = create_mcp_app(
            self.rag,
            token="test-token",
            host="127.0.0.1",
            port=61122,
            allowed_hosts=["192.0.2.10:*"],
        )
        with TestClient(app) as client:
            response = client.post("/mcp", headers=headers, json=_initialize())
        self.assertNotEqual(response.status_code, 421)

    def test_body_limit(self) -> None:
        app = create_mcp_app(
            self.rag,
            token="test-token",
            max_body_bytes=32,
        )
        with TestClient(app) as client:
            response = client.post(
                "/knowledge/search",
                content=b"x" * 64,
                headers={
                    "Authorization": "Bearer test-token",
                    "Content-Type": "application/json",
                },
            )
        self.assertEqual(response.status_code, 413)

    def test_search_knowledge_with_filters(self) -> None:
        with TestClient(self.app()) as client:
            response = client.post(
                "/knowledge/search",
                json={
                    "question": "RFID",
                    "top_k": 5,
                    "filters": {"tags": ["protocol"]},
                },
                headers={"Authorization": "Bearer test-token"},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["no_result"])
        self.assertEqual(len(payload["results"]), 1)
        hit = payload["results"][0]
        self.assertEqual(hit["source"], "protocol.md")
        self.assertEqual(hit["title"], "RFID 通信协议")
        self.assertEqual(payload["knowledge_base"]["id"], "kb")
        self.assertEqual(hit["relevance"], 0.83)

    def test_search_rejects_unknown_knowledge_base(self) -> None:
        with TestClient(self.app()) as client:
            response = client.post(
                "/knowledge/search",
                json={"question": "RFID", "knowledge_base_id": "missing"},
                headers={"Authorization": "Bearer test-token"},
            )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json()["code"], "knowledge_base_not_found"
        )

    def test_parse_text_document_from_base64(self) -> None:
        data = base64.b64encode(
            "第一页\n波特率 115200".encode("utf-8")
        ).decode()
        with TestClient(self.app()) as client:
            response = client.post(
                "/documents/parse",
                json={
                    "file_base64": data,
                    "filename": "notes.txt",
                },
                headers={"Authorization": "Bearer test-token"},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["page_count"], 1)
        self.assertIn("波特率 115200", payload["markdown"])
        self.assertIn("notes.txt", payload["filename"])

    def test_parse_document_by_file_id(self) -> None:
        with TestClient(self.app()) as client:
            response = client.post(
                "/documents/parse",
                json={"file_id": "kb:manual.md"},
                headers={"Authorization": "Bearer test-token"},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["title"], "RFID 读写器手册")
        self.assertIn("13.56 MHz", payload["markdown"])

    def test_parse_document_rejects_outside_path(self) -> None:
        with TestClient(self.app()) as client:
            response = client.post(
                "/documents/parse",
                json={"file_id": "../../etc/passwd"},
                headers={"Authorization": "Bearer test-token"},
            )
        self.assertEqual(response.status_code, 404)

    def test_ocr_image_returns_page_blocks(self) -> None:
        data = base64.b64encode(b"fake-png-bytes").decode()
        with mock.patch.object(
            ocr_module, "ocr_image", return_value="识别出的文字"
        ) as ocr_call:
            with TestClient(self.app()) as client:
                response = client.post(
                    "/ocr/image",
                    json={"image_base64": data, "filename": "page.png"},
                    headers={"Authorization": "Bearer test-token"},
                )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["text"], "识别出的文字")
        self.assertEqual(payload["page"], 1)
        self.assertEqual(payload["blocks"][0]["text"], "识别出的文字")
        self.assertIsNone(payload["blocks"][0]["bbox"])
        ocr_call.assert_called_once()

    def test_extract_fields(self) -> None:
        fake = {
            "fields": {"model": "R-200", "baud": 115200},
            "evidence": [
                {"field": "model", "quote": "型号 R-200", "page": 1}
            ],
        }
        with mock.patch.object(
            llm, "chat_json", return_value=fake
        ) as chat:
            with TestClient(self.app()) as client:
                response = client.post(
                    "/documents/extract",
                    json={
                        "text": "型号 R-200，波特率 115200。",
                        "schema": {
                            "type": "object",
                            "properties": {
                                "model": {"type": "string"},
                                "baud": {"type": "integer"},
                            },
                        },
                    },
                    headers={"Authorization": "Bearer test-token"},
                )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["fields"]["model"], "R-200")
        self.assertEqual(payload["evidence"][0]["quote"], "型号 R-200")
        self.assertEqual(payload["model"], "stub-chat")
        self.assertIn("schema", chat.call_args.kwargs)

    def test_summarize_text(self) -> None:
        fake = {"summary": "设备使用 RFID。", "key_points": ["13.56 MHz"]}
        with mock.patch.object(llm, "chat_json", return_value=fake):
            with TestClient(self.app()) as client:
                response = client.post(
                    "/text/summarize",
                    json={"text": "13.56 MHz 的 RFID 设备。"},
                    headers={"Authorization": "Bearer test-token"},
                )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["summary"], "设备使用 RFID。")
        self.assertEqual(payload["key_points"], ["13.56 MHz"])

    def test_classify_text(self) -> None:
        fake = {
            "category": "protocol",
            "confidence": 0.88,
            "rationale": "包含寄存器地址。",
        }
        with mock.patch.object(llm, "chat_json", return_value=fake):
            with TestClient(self.app()) as client:
                response = client.post(
                    "/text/classify",
                    json={
                        "text": "寄存器地址 0x10。",
                        "categories": ["manual", "protocol"],
                    },
                    headers={"Authorization": "Bearer test-token"},
                )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["category"], "protocol")
        self.assertEqual(payload["label"], "protocol")
        self.assertAlmostEqual(payload["confidence"], 0.88)

    def test_tools_are_registered_with_expected_names(self) -> None:
        server = build_mcp_server(self.rag)
        tools = asyncio.run(server.list_tools())
        names = sorted(tool.name for tool in tools)
        self.assertEqual(
            names,
            [
                "classify_text",
                "extract_fields",
                "ocr_image",
                "parse_document",
                "search_knowledge",
                "summarize_text",
            ],
        )

    def test_mcp_tool_call(self) -> None:
        server = build_mcp_server(self.rag)
        result = asyncio.run(
            server.call_tool(
                "search_knowledge",
                {"question": "RFID", "top_k": 1},
            )
        )
        if isinstance(result, tuple):
            result = result[0]
        text = "".join(
            str(getattr(block, "text", "")) for block in result
        )
        self.assertIn("manual.md", text)


if __name__ == "__main__":
    unittest.main()
