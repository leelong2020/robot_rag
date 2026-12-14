"""FastAPI Web 入口测试。

使用桩模块替代真实 RAG 调用，不访问 Ollama；
通过 FastAPI TestClient 验证 JSON 接口和前端静态资源托管。
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest import mock

from fastapi.testclient import TestClient

from backend.app.main import MAX_BODY_BYTES, create_app
from backend.app.services import imports as imports_service
from backend.app.services.search import MAX_QUESTION_CHARS, MAX_TOP_K


def make_pdf(text: str = "RFID troubleshooting: check serial port.") -> bytes:
    content = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        (
            b"<< /Length "
            + str(len(content)).encode()
            + b" >>\nstream\n"
            + content
            + b"\nendstream"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


class StubRag:
    EMBED_MODEL = "stub-embed"
    CHAT_MODEL = "stub-chat"
    MIN_SCORE = 0.25
    MIN_LEXICAL = 0.10
    SEMANTIC_ONLY_SCORE = 0.65
    NO_RESULT_GUIDANCE = ["原因一", "建议一"]
    FALLBACK_NOTICE = "以上回答由模型通用知识生成。"
    ALLOWED_SUFFIXES = {".md", ".txt", ".py", ".service"}
    IMPORT_ENABLED = True
    IMPORT_MAX_FILE_BYTES = 20 * 1024 * 1024
    IMPORT_MAX_FILES_PER_BATCH = 10
    IMPORT_MAX_BATCH_BYTES = 100 * 1024 * 1024
    IMPORT_MAX_PDF_PAGES = 500
    IMPORT_MAX_TEXT_CHARS = 2_000_000
    IMPORT_AUTO_REINDEX = True
    IMPORT_DEFAULT_STATUS = "unmarked"
    MCP_ENABLED = True
    MCP_HOST = "127.0.0.1"
    MCP_PORT = 61122
    MCP_TOKEN = "test-token"

    def __init__(self, kb_dir: Path | None = None) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.index_ready = True
        self.raise_on_ask: Exception | None = None
        self.KB_DIR = kb_dir or Path("/nonexistent-stub-kb")
        self.INDEX_DIR = Path("/nonexistent-stub-index")
        self.IMPORT_ORIGINAL_DIR = self.KB_DIR.parent / "imports"
        self.IMPORT_INGEST_DIR = self.KB_DIR.parent / "ingest"
        self.IMPORT_MAX_FILE_BYTES = 20 * 1024 * 1024
        self.IMPORT_MAX_PDF_BYTES = 200 * 1024 * 1024
        self.IMPORT_MAX_BATCH_BYTES = 500 * 1024 * 1024
        self.IMPORT_WORKER_ENABLED = True
        self.IMPORT_MAX_RETRIES = 2
        self.index_delay = 0.0
        self.index_chunks = 1
        self.warm_rows = [
            {"source": "sample.md", "lines": 8, "chunks": 1}
        ]
        self.manifest = {
            "files": 1,
            "chunks": 1,
            "embedding_model": self.EMBED_MODEL,
            "dimension": 3,
            "chunk_size": 400,
            "chunk_overlap_ratio": 0.1,
            "vector_backend": "chroma",
            "collection": "robot_docs_test",
            "storage_layout": {
                "hot": {"backend": "chroma", "mode": "embedded"},
                "warm": {"backend": "sqlite", "path": "warm/chunks_test.db"},
                "cold": {"backend": "filesystem", "path": str(self.KB_DIR)},
            },
        }

    def build_index(self, progress=None):
        self.calls.append({"action": "build_index"})
        if self.index_delay:
            time.sleep(self.index_delay)
        if progress is not None:
            progress({"stage": "done", "files": 1, "chunks": 1})

    def load_index(self):
        if not self.index_ready:
            raise SystemExit("索引不存在或不完整，请先执行 python src/rag.py index")
        warm = SimpleNamespace(catalog=lambda: list(self.warm_rows))
        return SimpleNamespace(
            manifest=dict(self.manifest),
            warm=warm,
            chunks=self.index_chunks,
            dimension=3,
        )

    def retrieve(self, question: str, top_k: int, timings=None):
        self.calls.append({"action": "retrieve", "question": question, "top_k": top_k})
        if timings is not None:
            timings.update(
                {
                    "load_index_ms": 1,
                    "embed_ms": 20,
                    "score_ms": 5,
                    "vector_ms": 3,
                    "rerank_ms": 2,
                    "total_ms": 26,
                }
            )
        if "无关" in question:
            return []
        return [
            {
                "source": "05-troubleshooting/index.md",
                "start_line": 1,
                "end_line": 3,
                "page_start": 4,
                "page_end": 4,
                "status": "draft",
                "text": "示例片段",
                "similarity": 0.5,
                "lexical_score": 0.4,
                "matched_terms": ["rfid"],
            }
        ]

    def ask(self, question: str, top_k: int):
        self.calls.append({"action": "ask", "question": question, "top_k": top_k})
        if self.raise_on_ask is not None:
            raise self.raise_on_ask
        if "无关" in question:
            return {
                "answer": "通用知识回答",
                "sources": [],
                "no_result": True,
                "fallback": True,
                "notice": self.FALLBACK_NOTICE,
                "guidance": list(self.NO_RESULT_GUIDANCE),
                "chat_model": self.CHAT_MODEL,
                "timings": {
                    "embed_ms": 20,
                    "vector_ms": 3,
                    "rerank_ms": 2,
                    "generate_ms": 30,
                    "total_ms": 55,
                },
            }
        return {
            "answer": "测试回答 [S1]",
            "sources": self.retrieve(question, top_k),
            "no_result": False,
            "guidance": [],
            "chat_model": self.CHAT_MODEL,
            "timings": {
                "embed_ms": 20,
                "vector_ms": 3,
                "rerank_ms": 2,
                "generate_ms": 15,
                "total_ms": 40,
            },
        }


class WebTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.kb_dir = Path(self.temp_dir.name) / "kb"
        self.kb_dir.mkdir()
        (self.kb_dir / "sample.md").write_text(
            "---\n"
            "title: 示例文档\n"
            "status: draft\n"
            "tags: [rfid, 排查]\n"
            "---\n"
            "\n"
            "# 示例标题\n"
            "\n"
            "这是一段示例正文，用于测试文档接口。\n",
            encoding="utf-8",
        )
        self.stub = StubRag(self.kb_dir)
        self.stub.IMPORT_ORIGINAL_DIR = Path(self.temp_dir.name) / "originals"
        self.stub.INDEX_DIR = Path(self.temp_dir.name) / "storage"
        self.stub.INDEX_DIR.mkdir()

        self.dist = Path(self.temp_dir.name) / "frontend"
        (self.dist / "assets").mkdir(parents=True)
        (self.dist / "index.html").write_text(
            "<!doctype html><html><body><div id=\"app\"></div></body></html>",
            encoding="utf-8",
        )
        (self.dist / "assets" / "app.js").write_text(
            "console.log('robot rag');", encoding="utf-8"
        )
        self.client = TestClient(
            create_app(rag_module=self.stub, static_dir=self.dist)
        )

    def tearDown(self) -> None:
        worker = getattr(self.client.app.state, "ingestion_worker", None)
        if worker is not None:
            worker.stop()
        self.client.close()
        self.temp_dir.cleanup()

    def request(
        self,
        path: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        content_type: str = "application/json",
    ):
        headers = {"Content-Type": content_type} if body is not None else {}
        response = self.client.request(method, path, content=body, headers=headers)
        return response.status_code, response.headers, response.content

    def post_json(self, path: str, payload: Any):
        return self.request(
            path,
            method="POST",
            body=json.dumps(payload).encode("utf-8"),
        )

    def put_json(self, path: str, payload: Any):
        return self.request(
            path,
            method="PUT",
            body=json.dumps(payload).encode("utf-8"),
        )

    def delete(self, path: str):
        return self.request(path, method="DELETE")

    def post_multipart(
        self,
        path: str,
        files: List[tuple[str, str, bytes]],
        fields: Dict[str, str] | None = None,
    ):
        response = self.client.post(
            path,
            files=[(name, (filename, data)) for name, filename, data in files],
            data=fields or {},
        )
        return response.status_code, response.headers, response.content

    def test_static_pages(self) -> None:
        for path, content_type in (
            ("/", "text/html"),
            ("/knowledge", "text/html"),
            ("/assets/app.js", "text/javascript"),
        ):
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertIn(content_type, headers["Content-Type"])
                self.assertGreater(len(body), 10)

        status, headers, _ = self.request("/")
        self.assertIn("Content-Security-Policy", headers)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])

    def test_api_docs_available(self) -> None:
        status, _, body = self.request("/api/openapi.json")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertIn("/api/ask", payload["paths"])
        self.assertIn("/api/documents", payload["paths"])

    def test_frontend_not_built_returns_hint(self) -> None:
        client = TestClient(
            create_app(
                rag_module=self.stub,
                static_dir=Path(self.temp_dir.name) / "missing-dist",
            )
        )
        try:
            response = client.get("/")
        finally:
            client.close()

        self.assertEqual(response.status_code, 503)
        payload = response.json()
        self.assertEqual(payload["code"], "frontend_not_built")
        self.assertIn("pnpm run build", payload["error"])

    def test_health_ready(self) -> None:
        status, _, body = self.request("/api/health")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["index"]["ready"])
        self.assertEqual(payload["index"]["chunks"], 1)
        self.assertEqual(payload["models"]["chat"], "stub-chat")

    def test_root_health_endpoint(self) -> None:
        status, _, body = self.request("/health")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["index_ready"])
        self.assertEqual(payload["chat_model"], "stub-chat")
        self.assertEqual(payload["embedding_model"], "stub-embed")

    def test_health_without_index(self) -> None:
        self.stub.index_ready = False
        status, _, body = self.request("/api/health")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["index"]["ready"])
        self.assertIn("索引", payload["index"]["error"])

    def test_config_endpoint(self) -> None:
        status, _, body = self.request("/api/config")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["embedding_model"], "stub-embed")
        self.assertEqual(payload["chat_model"], "stub-chat")
        self.assertEqual(payload["retrieval"]["min_score"], 0.25)
        self.assertEqual(payload["vector"]["backend"], "chroma")
        self.assertEqual(payload["vector"]["mode"], "embedded")
        self.assertIn("web", payload)
        self.assertIn("mcp", payload)
        self.assertEqual(payload["mcp"]["port"], 61122)
        self.assertEqual(len(payload["mcp"]["tools"]), 6)

    def test_documents_endpoint_falls_back_to_kb_scan(self) -> None:
        status, _, body = self.request("/api/documents")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["documents"][0]["title"], "示例文档")
        self.assertEqual(payload["documents"][0]["status"], "draft")

    def test_documents_endpoint_groups_index_chunks(self) -> None:
        self.stub.warm_rows = [
            {"source": "sample.md", "lines": 20, "chunks": 2}
        ]
        self.stub.index_chunks = 2

        status, _, body = self.request("/api/documents")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 1)
        document = payload["documents"][0]
        self.assertEqual(document["chunks"], 2)
        self.assertEqual(document["lines"], 9)
        self.assertEqual(document["title"], "示例文档")
        self.assertIn("rfid", document["tags"])

    def test_document_endpoint_returns_content(self) -> None:
        status, _, body = self.request("/api/document?source=sample.md")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["title"], "示例文档")
        self.assertEqual(payload["status"], "draft")
        self.assertIn("rfid", payload["tags"])
        self.assertIn("示例正文", payload["content"])

    def test_document_endpoint_rejects_traversal(self) -> None:
        status, _, body = self.request(
            "/api/document?source=../outside.md"
        )
        self.assertEqual(status, 403)
        self.assertIn("error", json.loads(body))

    def test_document_endpoint_rejects_unknown_file(self) -> None:
        status, _, body = self.request("/api/document?source=nope.md")
        self.assertEqual(status, 404)

    def test_document_endpoint_requires_source(self) -> None:
        status, _, body = self.request("/api/document")
        self.assertEqual(status, 400)

    def test_document_update_saves_content_and_backup(self) -> None:
        self.stub.IMPORT_AUTO_REINDEX = False
        content = (
            "---\n"
            "title: 更新后的文档\n"
            "status: verified\n"
            "---\n"
            "\n"
            "# 更新后的文档\n"
            "\n"
            "这是二次编辑后的正文。\n"
        )
        status, _, body = self.put_json(
            "/api/document", {"source": "sample.md", "content": content}
        )
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "sample.md")
        self.assertEqual(payload["title"], "更新后的文档")
        self.assertEqual(payload["status"], "verified")
        self.assertEqual(payload["reindex"]["state"], "idle")
        self.assertEqual(
            (self.kb_dir / "sample.md").read_text(encoding="utf-8"), content
        )

        backup = self.stub.INDEX_DIR / payload["backup"]
        self.assertTrue(backup.is_file())
        self.assertIn("示例正文", backup.read_text(encoding="utf-8"))

    def test_document_update_accepts_body_above_default_json_limit(self) -> None:
        self.stub.IMPORT_AUTO_REINDEX = False
        content = "# 大文档\n\n" + ("内容" * 40_000) + "\n"
        self.assertGreater(len(content.encode("utf-8")), MAX_BODY_BYTES)

        status, _, body = self.put_json(
            "/api/document", {"source": "sample.md", "content": content}
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            (self.kb_dir / "sample.md").read_text(encoding="utf-8"), content
        )

    def test_document_update_rejects_invalid_content_and_paths(self) -> None:
        self.stub.IMPORT_AUTO_REINDEX = False
        cases = [
            (
                {"source": "sample.md", "content": "  \n"},
                400,
                "不能为空",
            ),
            (
                {"source": "sample.md", "content": "bad\x00content"},
                400,
                "空字符",
            ),
            (
                {"source": "../outside.md", "content": "内容"},
                403,
                "非法",
            ),
            (
                {"source": "sample.json", "content": "内容"},
                400,
                "不支持",
            ),
        ]
        for payload, expected, message in cases:
            with self.subTest(payload=payload):
                status, _, body = self.put_json("/api/document", payload)
                self.assertEqual(status, expected)
                self.assertIn(message, json.loads(body)["error"])

    def test_document_write_disabled(self) -> None:
        self.stub.IMPORT_ENABLED = False
        status, _, body = self.put_json(
            "/api/document", {"source": "sample.md", "content": "内容"}
        )
        self.assertEqual(status, 403)
        self.assertIn("禁用", json.loads(body)["error"])

        status, _, _ = self.delete("/api/document?source=sample.md")
        self.assertEqual(status, 403)
        self.assertTrue((self.kb_dir / "sample.md").is_file())

    def test_document_update_triggers_background_reindex(self) -> None:
        self.stub.IMPORT_AUTO_REINDEX = True
        status, _, body = self.put_json(
            "/api/document",
            {"source": "sample.md", "content": "# 更新\n\n新正文。\n"},
        )
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertIn(payload["reindex"]["state"], {"running", "done"})

        state = payload["reindex"]["state"]
        for _ in range(40):
            if state != "running":
                break
            time.sleep(0.05)
            _, _, body = self.request("/api/index/status")
            state = json.loads(body)["state"]
        self.assertEqual(state, "done")
        self.assertTrue(
            any(call.get("action") == "build_index" for call in self.stub.calls)
        )

    def test_document_update_queues_while_reindex_running(self) -> None:
        self.stub.IMPORT_AUTO_REINDEX = True
        self.stub.index_delay = 0.3
        status, _, _ = self.post_json("/api/index/rebuild", {})
        self.assertEqual(status, 202)

        status, _, body = self.put_json(
            "/api/document",
            {"source": "sample.md", "content": "# 排队更新\n\n新正文。\n"},
        )
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["reindex"]["state"], "running")
        self.assertTrue(payload["reindex"]["queued"])

        state = "running"
        for _ in range(100):
            if state != "running":
                break
            time.sleep(0.05)
            _, _, body = self.request("/api/index/status")
            state = json.loads(body)["state"]
        self.assertEqual(state, "done")
        self.assertGreaterEqual(
            sum(
                1
                for call in self.stub.calls
                if call.get("action") == "build_index"
            ),
            2,
        )

    def test_document_delete_moves_to_trash(self) -> None:
        self.stub.IMPORT_AUTO_REINDEX = False
        status, _, body = self.delete("/api/document?source=sample.md")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["deleted"])
        self.assertEqual(payload["source"], "sample.md")
        self.assertFalse((self.kb_dir / "sample.md").exists())
        backup = self.stub.INDEX_DIR / payload["backup"]
        self.assertTrue(backup.is_file())
        self.assertIn("示例正文", backup.read_text(encoding="utf-8"))

        status, _, _ = self.request("/api/document?source=sample.md")
        self.assertEqual(status, 404)
        _, _, docs_body = self.request("/api/documents")
        self.assertEqual(json.loads(docs_body)["total"], 0)

    def test_document_delete_rejects_traversal(self) -> None:
        status, _, body = self.delete("/api/document?source=../outside.md")
        self.assertEqual(status, 403)
        self.assertIn("非法", json.loads(body)["error"])

    def test_delete_imported_document_clears_manifest(self) -> None:
        self.stub.IMPORT_AUTO_REINDEX = False
        status, _, body = self.post_multipart(
            "/api/import",
            [("files", "notes.txt", b"RFID check serial port")],
            {"auto_reindex": "false"},
        )
        imported = json.loads(body)["imported"][0]
        manifest_path = self.stub.IMPORT_ORIGINAL_DIR / "imports.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(len(manifest), 1)

        status, _, _ = self.delete(
            f"/api/document?source={urllib.parse.quote(imported['source'])}"
        )
        self.assertEqual(status, 200)
        self.assertFalse((self.kb_dir / imported["source"]).exists())
        self.assertEqual(
            json.loads(manifest_path.read_text(encoding="utf-8")), {}
        )

    def test_documents_skip_deleted_files_before_reindex(self) -> None:
        self.stub.warm_rows = [
            {"source": "sample.md", "lines": 5, "chunks": 1},
            {"source": "deleted.md", "lines": 3, "chunks": 1},
        ]
        self.stub.index_chunks = 2

        status, _, body = self.request("/api/documents")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["documents"][0]["source"], "sample.md")

    def test_search_endpoint(self) -> None:
        status, _, body = self.post_json(
            "/api/search", {"question": "RFID 没有数据", "top_k": 3}
        )
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertFalse(payload["no_result"])
        self.assertEqual(payload["sources"][0]["source"], "05-troubleshooting/index.md")
        self.assertEqual(self.stub.calls[-1]["top_k"], 3)
        self.assertIn("elapsed_ms", payload)
        self.assertIn("timings", payload)
        self.assertGreater(payload["timings"]["embed_ms"], 0)
        self.assertEqual(payload["sources"][0]["page_label"], "第 4 页")

    def test_classify_endpoint_returns_suggestion(self) -> None:
        suggestion = {
            "category": "troubleshooting",
            "label": "故障记录",
            "confidence": 0.7,
            "probabilities": {"troubleshooting": 0.7},
            "model": "tev1:4b",
            "requires_confirmation": True,
            "note": "请人工确认",
        }
        with mock.patch.object(
            imports_service,
            "classify_document",
            return_value=suggestion,
        ) as classify:
            status, _, body = self.post_json(
                "/api/classify",
                {"title": "故障记录", "excerpt": "E01 无法启动"},
            )

        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["category"], "troubleshooting")
        self.assertTrue(payload["requires_confirmation"])
        classify.assert_called_once_with("故障记录", "E01 无法启动")

    def test_search_no_result(self) -> None:
        status, _, body = self.post_json(
            "/api/search", {"question": "无关的问题", "top_k": 5}
        )
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["no_result"])
        self.assertEqual(payload["sources"], [])
        self.assertEqual(payload["guidance"], self.stub.NO_RESULT_GUIDANCE)

    def test_import_formats_endpoint(self) -> None:
        status, _, body = self.request("/api/import/formats")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])
        extensions = {item["extension"] for item in payload["formats"]}
        self.assertIn(".pdf", extensions)
        self.assertIn(".docx", extensions)
        self.assertIn("limits", payload)

    def test_import_preview_does_not_write(self) -> None:
        status, _, body = self.post_multipart(
            "/api/import/preview",
            [("files", "notes.txt", b"RFID check serial port")],
        )
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertEqual(len(payload["files"]), 1)
        self.assertEqual(payload["files"][0]["format"], ".txt")
        self.assertIn("RFID check serial port", payload["files"][0]["preview"])
        self.assertFalse((self.kb_dir / "imports").exists())

    def test_import_document_and_duplicate(self) -> None:
        data = "RFID 排查笔记".encode("utf-8")
        status, _, body = self.post_multipart(
            "/api/import",
            [("files", "notes.txt", data)],
            {"status": "draft", "tags": "rfid", "auto_reindex": "false"},
        )
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertEqual(len(payload["imported"]), 1)
        source = payload["imported"][0]["source"]
        self.assertTrue(source.startswith("imports/"))
        self.assertTrue((self.kb_dir / source).is_file())
        self.assertEqual(payload["reindex"]["state"], "idle")
        content = (self.kb_dir / source).read_text(encoding="utf-8")
        self.assertIn("status: draft", content)
        self.assertIn("RFID 排查笔记", content)

        # 新文档即使还没重建索引，也应出现在文档目录的兜底扫描里。
        _, _, docs_body = self.request("/api/documents")
        documents = json.loads(docs_body)["documents"]
        self.assertIn(source, {item["source"] for item in documents})

        status, _, body = self.post_multipart(
            "/api/import",
            [("files", "notes.txt", data)],
            {"auto_reindex": "false"},
        )
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["duplicates"]), 1)
        self.assertEqual(payload["duplicates"][0]["source"], source)

    def test_async_pdf_import_reports_progress_and_dedupes(self) -> None:
        data = make_pdf("RFID manual page one.")
        status, _, body = self.post_multipart(
            "/api/import",
            [("files", "manual.pdf", data)],
            {
                "auto_reindex": "false",
                "sync": "false",
                "ocr_mode": "off",
            },
        )
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["tasks"]), 1)
        task_id = payload["tasks"][0]["task_id"]

        task: Dict[str, Any] = {}
        for _ in range(100):
            _, _, task_body = self.request(f"/api/ingestion/tasks/{task_id}")
            task = json.loads(task_body)
            if task["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)

        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["stage"], "completed")
        self.assertEqual(task["progress"], 100)
        source = task["result"]["source"]
        self.assertTrue((self.kb_dir / source).is_file())
        document_id = task["document_id"]
        pages_dir = (
            Path(self.stub.IMPORT_INGEST_DIR)
            / "documents"
            / document_id
            / "pages"
        )
        self.assertTrue((pages_dir / "0001.md").is_file())
        self.assertTrue(
            (
                Path(self.stub.IMPORT_INGEST_DIR)
                / "uploads"
                / document_id
                / "source.pdf"
            ).is_file()
        )

        _, _, dup_body = self.post_multipart(
            "/api/import",
            [("files", "manual.pdf", data)],
            {"auto_reindex": "false", "sync": "false", "ocr_mode": "off"},
        )
        duplicate = json.loads(dup_body)
        self.assertEqual(duplicate["tasks"], [])
        self.assertEqual(len(duplicate["duplicates"]), 1)
        self.assertEqual(duplicate["duplicates"][0]["source"], source)

    def test_chunked_upload_and_import_from_upload(self) -> None:
        data = make_pdf("Chunked upload manual.")
        status, _, body = self.post_json(
            "/api/uploads/init",
            {"filename": "chunked.pdf", "size": len(data)},
        )
        session = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(session["total_chunks"], 1)
        upload_id = session["upload_id"]

        response = self.client.put(
            f"/api/uploads/{upload_id}/parts/0",
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(response.status_code, 200)
        progress = response.json()
        self.assertEqual(progress["uploaded_chunks"], [0])

        status, _, body = self.post_json(
            f"/api/uploads/{upload_id}/complete", {}
        )
        completed = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(completed["size"], len(data))
        self.assertEqual(
            completed["sha256"],
            hashlib.sha256(data).hexdigest(),
        )

        status, _, body = self.post_json(
            "/api/import/from-upload",
            {
                "upload_id": upload_id,
                "auto_reindex": False,
                "ocr_mode": "off",
            },
        )
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["tasks"]), 1)
        task_id = payload["tasks"][0]["task_id"]

        task: Dict[str, Any] = {}
        for _ in range(100):
            _, _, task_body = self.request(f"/api/ingestion/tasks/{task_id}")
            task = json.loads(task_body)
            if task["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        self.assertEqual(task["status"], "completed")
        self.assertTrue((self.kb_dir / task["result"]["source"]).is_file())

    def test_reimport_same_filename_replaces_old_version(self) -> None:
        from src import ingest as ingest_module

        first = "第一版：RFID 供电检查".encode("utf-8")
        status, _, body = self.post_multipart(
            "/api/import",
            [("files", "manual.txt", first)],
            {"auto_reindex": "false"},
        )
        payload = json.loads(body)
        self.assertEqual(status, 200)
        source = payload["imported"][0]["source"]

        second = "第二版：RFID 先检查串口".encode("utf-8")
        status, _, body = self.post_multipart(
            "/api/import",
            [("files", "manual.txt", second)],
            {"auto_reindex": "false"},
        )
        replaced = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(len(replaced["imported"]), 1)
        self.assertEqual(replaced["imported"][0]["source"], source)
        content = (self.kb_dir / source).read_text(encoding="utf-8")
        self.assertIn("第二版", content)

        current = ingest_module.find_document_by_key("manual.txt", "")
        self.assertIsNotNone(current)
        self.assertEqual(current["source"], source)
        self.assertEqual(
            current["file_hash"], hashlib.sha256(second).hexdigest()
        )

    def test_import_rejects_legacy_doc(self) -> None:
        status, _, body = self.post_multipart(
            "/api/import",
            [("files", "legacy.doc", b"\xd0\xcf\x11\xe0rest")],
        )
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertEqual(payload["imported"], [])
        self.assertEqual(len(payload["failed"]), 1)
        self.assertEqual(payload["failed"][0]["code"], "unsupported_format")

    def test_import_triggers_background_reindex(self) -> None:
        status, _, body = self.post_multipart(
            "/api/import",
            [("files", "notes.txt", b"RFID notes for reindex")],
            {"auto_reindex": "true"},
        )
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertEqual(len(payload["imported"]), 1)
        self.assertIn(payload["reindex"]["state"], {"running", "done"})

        state = payload["reindex"]["state"]
        for _ in range(40):
            if state != "running":
                break
            time.sleep(0.05)
            _, _, body = self.request("/api/index/status")
            state = json.loads(body)["state"]
        self.assertEqual(state, "done")
        self.assertTrue(
            any(call.get("action") == "build_index" for call in self.stub.calls)
        )

    def test_rebuild_endpoint_reports_conflict(self) -> None:
        self.stub.index_delay = 0.3
        status, _, body = self.post_json("/api/index/rebuild", {})
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(body)["state"], "running")

        status, _, body = self.post_json("/api/index/rebuild", {})
        self.assertEqual(status, 409)
        self.assertIn("error", json.loads(body))

        for _ in range(60):
            _, _, body = self.request("/api/index/status")
            if json.loads(body)["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(json.loads(body)["state"], "done")

    def test_import_requires_files(self) -> None:
        status, _, body = self.post_multipart("/api/import", [], {})
        self.assertEqual(status, 400)
        self.assertIn("没有选择文件", json.loads(body)["error"])

    def test_ask_endpoint(self) -> None:
        status, _, body = self.post_json(
            "/api/ask", {"question": "RFID 没有数据", "top_k": 2}
        )
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertEqual(payload["answer"], "测试回答 [S1]")
        self.assertEqual(len(payload["sources"]), 1)
        self.assertEqual(payload["chat_model"], "stub-chat")
        self.assertIn("timings", payload)
        self.assertGreater(payload["timings"]["generate_ms"], 0)

    def test_ask_no_result_falls_back_to_chat(self) -> None:
        status, _, body = self.post_json(
            "/api/ask", {"question": "无关的问题", "top_k": 5}
        )
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["no_result"])
        self.assertTrue(payload["fallback"])
        self.assertEqual(payload["answer"], "通用知识回答")
        self.assertEqual(payload["sources"], [])
        self.assertEqual(payload["notice"], self.stub.FALLBACK_NOTICE)
        self.assertIn("generate_ms", payload["timings"])

    def test_ask_without_chat_model_returns_503(self) -> None:
        self.stub.raise_on_ask = SystemExit("请先设置 CHAT_MODEL")
        status, _, body = self.post_json(
            "/api/ask", {"question": "RFID 没有数据"}
        )
        payload = json.loads(body)

        self.assertEqual(status, 503)
        self.assertIn("CHAT_MODEL", payload["error"])

    def test_invalid_requests(self) -> None:
        cases = [
            (
                "not-json",
                self.request(
                    "/api/ask",
                    method="POST",
                    body=b"not json",
                ),
                400,
            ),
            (
                "wrong-content-type",
                self.request(
                    "/api/ask",
                    method="POST",
                    body=b"{}",
                    content_type="text/plain",
                ),
                400,
            ),
            (
                "missing-question",
                self.post_json("/api/ask", {}),
                400,
            ),
            (
                "blank-question",
                self.post_json("/api/ask", {"question": "   "}),
                400,
            ),
            (
                "long-question",
                self.post_json(
                    "/api/ask", {"question": "x" * (MAX_QUESTION_CHARS + 1)}
                ),
                400,
            ),
            (
                "top-k-too-large",
                self.post_json(
                    "/api/ask", {"question": "RFID", "top_k": MAX_TOP_K + 1}
                ),
                400,
            ),
            (
                "top-k-not-int",
                self.post_json(
                    "/api/ask", {"question": "RFID", "top_k": "5"}
                ),
                400,
            ),
        ]

        for name, (status, _, body), expected in cases:
            with self.subTest(name=name):
                self.assertEqual(status, expected)
                self.assertIn("error", json.loads(body))

    def test_unknown_path_returns_404(self) -> None:
        status, _, body = self.request("/api/nope")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["code"], "not_found")

        status, _, body = self.request(
            "/api/nope",
            method="POST",
            body=b"{}",
        )
        self.assertEqual(status, 404)

    def test_head_request_has_no_body(self) -> None:
        status, headers, body = self.request("/", method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertGreater(int(headers["Content-Length"]), 0)

    def test_favicon_returns_no_content(self) -> None:
        status, _, body = self.request("/favicon.ico")
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")


if __name__ == "__main__":
    unittest.main()
