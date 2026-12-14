"""RAG 核心流程测试。

测试不访问真实 Ollama 服务：通过 FakeClient 提供确定性的向量和回答，
重点验证切分、索引、检索、模型一致性检查和问答上下文拼装。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from src import rag


class FakeClient:
    """用关键词计数模拟 Embedding，用固定文本模拟对话模型。"""

    def __init__(self) -> None:
        self.chat_calls = []

    @staticmethod
    def _vector(text: str) -> list[float]:
        lowered = text.lower()
        vector = np.array(
            [
                lowered.count("rfid") + 0.1,
                lowered.count("network") + 0.1,
                lowered.count("flash") + 0.1,
                0.1,
            ],
            dtype=np.float32,
        )
        return (vector / np.linalg.norm(vector)).tolist()

    def embed(self, model, input, truncate=None, **kwargs):
        texts = [input] if isinstance(input, str) else list(input)
        return {"embeddings": [self._vector(text) for text in texts]}

    def chat(self, model, messages, **kwargs):
        self.chat_calls.append(
            {"model": model, "messages": messages, "kwargs": kwargs}
        )
        return {"message": {"role": "assistant", "content": "测试回答 [S1]"}}

    def __getattr__(self, name):
        raise AssertionError(f"未预期的客户端调用：{name}")


class RagTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.kb_dir = root / "knowledge"
        self.index_dir = root / "storage"
        self.kb_dir.mkdir()

        self.original = {
            "KB_DIR": rag.KB_DIR,
            "INDEX_DIR": rag.INDEX_DIR,
            "EMBED_MODEL": rag.EMBED_MODEL,
            "CHAT_MODEL": rag.CHAT_MODEL,
            "CHUNK_SIZE": rag.CHUNK_SIZE,
            "OVERLAP_RATIO": rag.OVERLAP_RATIO,
            "BATCH_SIZE": rag.BATCH_SIZE,
            "MIN_SCORE": rag.MIN_SCORE,
            "MIN_LEXICAL": rag.MIN_LEXICAL,
            "SEMANTIC_ONLY_SCORE": rag.SEMANTIC_ONLY_SCORE,
            "ALLOW_GENERAL_FALLBACK": rag.ALLOW_GENERAL_FALLBACK,
            "client": rag.client,
        }

        rag.KB_DIR = self.kb_dir
        rag.INDEX_DIR = self.index_dir
        rag.EMBED_MODEL = "fake-embed"
        rag.CHAT_MODEL = "fake-chat"
        rag.CHUNK_SIZE = 120
        rag.OVERLAP_RATIO = 0.10
        rag.BATCH_SIZE = 2
        rag.MIN_SCORE = 0.25
        rag.MIN_LEXICAL = 0.10
        rag.SEMANTIC_ONLY_SCORE = 0.65
        rag.ALLOW_GENERAL_FALLBACK = False
        rag.client = FakeClient()

        (self.kb_dir / "rfid.md").write_text(
            "---\n"
            "title: RFID 排查\n"
            "status: draft\n"
            "---\n"
            "\n"
            "# RFID 无数据\n"
            "\n"
            "RFID 读不到数据时，先检查串口设备、供电和协议参数。\n"
            "RFID 服务日志可以通过 journalctl 查看。\n"
            "RFID 帧格式仍需厂商协议确认。\n",
            encoding="utf-8",
        )
        (self.kb_dir / "network.md").write_text(
            "---\n"
            "status: verified\n"
            "---\n"
            "\n"
            "# 网络\n"
            "\n"
            "network 服务未启动时，检查 systemd unit 和网卡配置。\n",
            encoding="utf-8",
        )
        (self.kb_dir / "notes.txt").write_text(
            "flash procedure uses the vendor tool.\n", encoding="utf-8"
        )
        (self.kb_dir / "ignored.json").write_text("{}", encoding="utf-8")
        (self.kb_dir / ".hidden.md").write_text(
            "hidden content\n", encoding="utf-8"
        )
        hidden_dir = self.kb_dir / ".git"
        hidden_dir.mkdir()
        (hidden_dir / "config.md").write_text(
            "hidden directory\n", encoding="utf-8"
        )

    def tearDown(self) -> None:
        for name, value in self.original.items():
            setattr(rag, name, value)
        self.temp_dir.cleanup()

    def build(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            rag.build_index()

    def test_get_status(self) -> None:
        self.assertEqual(
            rag.get_status("---\nstatus: draft\n---\n正文"), "draft"
        )
        self.assertEqual(
            rag.get_status("---\nstatus: 'verified'\n---\n正文"), "verified"
        )
        self.assertEqual(rag.get_status("---\ntitle: x\n---\n"), "unmarked")
        self.assertEqual(rag.get_status("正文\nstatus: draft\n"), "unmarked")
        self.assertEqual(rag.get_status(""), "unmarked")

    def test_split_document_keeps_line_numbers_and_overlap(self) -> None:
        text = "\n".join(f"第 {number} 行内容" for number in range(1, 61))
        chunks = list(rag.split_document(text, "sample.md"))

        self.assertGreater(len(chunks), 1)
        self.assertEqual(chunks[0]["start_line"], 1)
        self.assertEqual(chunks[-1]["end_line"], 60)
        self.assertTrue(all(item["source"] == "sample.md" for item in chunks))
        self.assertTrue(all(item["text"] for item in chunks))

        covered = set()
        for item in chunks:
            covered.update(range(item["start_line"], item["end_line"] + 1))
        self.assertEqual(covered, set(range(1, 61)))

        for previous, current in zip(chunks, chunks[1:]):
            self.assertLessEqual(
                current["start_line"], previous["end_line"] + 1
            )
            self.assertGreater(
                current["start_line"], previous["start_line"]
            )

    def test_split_document_handles_single_long_line(self) -> None:
        text = "x" * 1000 + "\nnext line"
        chunks = list(rag.split_document(text, "long.md"))

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(rag.estimate_tokens(item["text"]) <= 120 for item in chunks))
        self.assertEqual(chunks[-1]["end_line"], 2)
        self.assertIn("next line", chunks[-1]["text"])
        self.assertGreaterEqual(
            "".join(item["text"] for item in chunks).count("x"), 1000
        )

    def test_chunking_respects_token_budget_and_overlap(self) -> None:
        rag.CHUNK_SIZE = 100
        rag.OVERLAP_RATIO = 0.2
        text = "\n".join(
            f"第{number}行：机器人运维知识库切块测试内容"
            for number in range(1, 51)
        )
        chunks = list(rag.split_document(text, "overlap.md"))

        self.assertGreater(len(chunks), 2)
        for item in chunks:
            self.assertLessEqual(rag.estimate_tokens(item["text"]), 100)

        for previous, current in zip(chunks, chunks[1:]):
            self.assertLess(current["start_line"], previous["end_line"] + 1)
            shared = set(
                range(previous["start_line"], previous["end_line"] + 1)
            ) & set(range(current["start_line"], current["end_line"] + 1))
            self.assertTrue(shared)

    def test_long_paragraph_splits_on_sentence_boundaries(self) -> None:
        rag.CHUNK_SIZE = 40
        rag.OVERLAP_RATIO = 0
        chunks = list(
            rag.split_document("第一句。" * 30, "sentences.md")
        )

        self.assertGreater(len(chunks), 1)
        self.assertTrue(
            all(
                rag.estimate_tokens(item["text"]) <= 40 for item in chunks
            )
        )
        self.assertTrue(
            all(item["text"].endswith("。") for item in chunks)
        )

    def test_estimate_tokens_handles_mixed_text(self) -> None:
        self.assertEqual(rag.estimate_tokens(""), 0)
        self.assertEqual(rag.estimate_tokens("中文四个字"), 5)
        self.assertEqual(rag.estimate_tokens("abcdefgh"), 2)

    def test_split_document_tracks_pdf_pages(self) -> None:
        text = (
            "---\nstatus: draft\n---\n\n"
            "<!-- 第 1 页 -->\n供电：24V。\n\n"
            "<!-- 第 2 页 -->\n串口：115200。\n\n"
            "<!-- 第 3 页 -->\n错误码 E01。"
        )
        chunks = list(rag.split_document(text, "manual.pdf.md"))

        self.assertTrue(all("<!--" not in item["text"] for item in chunks))
        self.assertEqual(chunks[0]["page_start"], 1)
        self.assertEqual(chunks[-1]["page_end"], 3)
        self.assertIn("第 1–3 页", rag.page_label(chunks[0]))

    def test_split_document_without_pages_keeps_none(self) -> None:
        chunks = list(rag.split_document("普通文本\n第二行", "note.md"))
        self.assertIsNone(chunks[0]["page_start"])
        self.assertIsNone(chunks[0]["page_end"])
        self.assertEqual(rag.page_label(chunks[0]), "")

    def test_build_index_skips_hidden_and_unsupported_files(self) -> None:
        self.build()

        index = rag.load_index()
        manifest = index.manifest
        sources = {item["source"] for item in index.warm.catalog()}

        self.assertEqual(manifest["files"], 3)
        self.assertEqual(manifest["embedding_model"], "fake-embed")
        self.assertEqual(manifest["dimension"], 4)
        self.assertEqual(manifest["chunks"], index.chunks)
        self.assertEqual(manifest["vector_backend"], "chroma")
        self.assertTrue(manifest["collection"].startswith("robot_docs_"))
        self.assertTrue((self.index_dir / "chroma").is_dir())
        self.assertTrue(index.warm.path.is_file())
        collection = rag._get_collection(manifest["collection"])
        self.assertEqual(collection.count(), index.chunks)
        self.assertEqual(collection.metadata.get("hnsw:space"), "cosine")
        self.assertIn("rfid.md", sources)
        self.assertIn("network.md", sources)
        self.assertIn("notes.txt", sources)
        self.assertNotIn("ignored.json", sources)
        self.assertNotIn(".hidden.md", sources)
        self.assertNotIn(".git/config.md", sources)

    def test_index_separates_hot_warm_and_cold_layers(self) -> None:
        self.build()
        index = rag.load_index()
        manifest = index.manifest

        layout = manifest["storage_layout"]
        self.assertEqual(layout["hot"]["backend"], "chroma")
        self.assertEqual(layout["warm"]["backend"], "sqlite")
        self.assertEqual(layout["cold"]["backend"], "filesystem")
        self.assertEqual(Path(layout["cold"]["path"]), self.kb_dir)
        self.assertEqual(
            Path(manifest["warm_store"]).name, index.warm.path.name
        )

        # 热层只有向量、doc_id 和过滤标量，不再保存正文。
        collection = rag._get_collection(manifest["collection"])
        stored = collection.get(include=["documents", "metadatas"])
        self.assertTrue(stored["ids"])
        self.assertTrue(all(item is None for item in stored["documents"]))
        self.assertTrue(
            all(
                set(item) <= {"source", "version", "status", "category"}
                for item in stored["metadatas"]
            )
        )

        # 温层按 doc_id 回查正文，冷层原始文件仍然存在。
        doc_id = stored["ids"][0]
        row = index.warm.fetch([doc_id])[doc_id]
        self.assertTrue(row["text"])
        self.assertTrue((self.kb_dir / row["source"]).is_file())

    def test_incremental_index_updates_sources_and_removes_old_chunks(self) -> None:
        self.build()
        first = rag.load_index()
        first_sources = dict(first.manifest["sources"])
        first_collection = first.manifest["collection"]
        first_warm = first.warm.path
        first_collection_count = rag._get_collection(first_collection).count()

        (self.kb_dir / "rfid.md").write_text(
            "---\n"
            "title: RFID 排查\n"
            "status: verified\n"
            "---\n"
            "\n"
            "# RFID 新版本\n"
            "\n"
            "RFID 新版本要求先检查供电，再检查串口。\n",
            encoding="utf-8",
        )
        (self.kb_dir / "extra.md").write_text(
            "# 新增文档\n\n增量索引应该只处理这个新增文件。\n",
            encoding="utf-8",
        )
        (self.kb_dir / "notes.txt").unlink()

        with contextlib.redirect_stdout(io.StringIO()):
            rag.build_index()

        second = rag.load_index()
        manifest = second.manifest
        sources = manifest["sources"]
        self.assertEqual(manifest["mode"], "incremental")
        self.assertEqual(manifest["collection"], first_collection)
        self.assertEqual(second.warm.path, first_warm)
        self.assertEqual(set(sources), {"rfid.md", "network.md", "extra.md"})
        self.assertNotEqual(
            sources["rfid.md"]["version"], first_sources["rfid.md"]["version"]
        )
        self.assertEqual(
            sources["network.md"]["version"],
            first_sources["network.md"]["version"],
        )
        self.assertEqual(manifest["chunks"], second.chunks)
        self.assertEqual(
            rag._get_collection(first_collection).count(), manifest["chunks"]
        )
        self.assertEqual(second.warm.count(), manifest["chunks"])
        self.assertGreaterEqual(
            rag._get_collection(first_collection).count(),
            1,
        )
        # 旧版本被清理后，集合规模不应无限增长。
        self.assertLessEqual(
            rag._get_collection(first_collection).count(),
            first_collection_count + 10,
        )

    def test_build_index_empty_knowledge_base(self) -> None:
        for path in self.kb_dir.iterdir():
            if path.is_file():
                path.unlink()
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stdout(io.StringIO()):
                rag.build_index()

    def test_retrieve_ranks_relevant_chunk_first(self) -> None:
        self.build()
        hits = rag.retrieve("RFID 没有数据，怎么排查？", top_k=2)

        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0]["source"], "rfid.md")
        self.assertEqual(hits[0]["status"], "draft")
        self.assertGreater(hits[0]["similarity"], 0)
        self.assertGreater(hits[0]["lexical_score"], 0)
        self.assertIn("rfid", hits[0]["matched_terms"])
        self.assertAlmostEqual(
            float(np.linalg.norm(rag.embed(["RFID"])[0])), 1.0, places=5
        )

    def test_retrieve_rejects_unrelated_question(self) -> None:
        self.build()
        hits = rag.retrieve("花儿为什么这样红？", top_k=5)
        self.assertEqual(hits, [])

    def test_expand_query_terms_maps_colloquial_phrases(self) -> None:
        terms = rag.expand_query_terms("服务起不来怎么办？")
        self.assertIn("启动", terms)
        self.assertNotIn("怎么", terms)
        self.assertNotIn("服务", terms)

    def test_expand_query_terms_keeps_can_interface(self) -> None:
        self.assertIn("can", rag.expand_query_terms("CAN 总线怎么配置？"))
        self.assertNotIn("can", rag.expand_query_terms("Can you help me?"))

    def test_answer_without_chat_model_keeps_guidance(self) -> None:
        self.build()
        rag.CHAT_MODEL = ""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            content = rag.answer("花儿为什么这样红？", top_k=5)

        self.assertEqual(content, "")
        self.assertEqual(rag.client.chat_calls, [])
        printed = output.getvalue()
        self.assertIn("没有找到与该问题相关的内容", printed)
        self.assertIn("未调用对话模型", printed)

    def test_ask_falls_back_to_general_knowledge(self) -> None:
        self.build()
        rag.ALLOW_GENERAL_FALLBACK = True
        result = rag.ask("花儿为什么这样红？", top_k=5)

        self.assertTrue(result["no_result"])
        self.assertTrue(result["fallback"])
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["guidance"], list(rag.NO_RESULT_GUIDANCE))
        self.assertEqual(result["notice"], rag.FALLBACK_NOTICE)
        self.assertEqual(result["answer"], "测试回答 [S1]")
        self.assertEqual(len(rag.client.chat_calls), 1)

        call = rag.client.chat_calls[0]
        self.assertEqual(call["model"], "fake-chat")
        self.assertEqual(call["kwargs"]["options"], {"temperature": 0})
        self.assertEqual(
            call["messages"][0],
            {"role": "system", "content": rag.FALLBACK_SYSTEM_PROMPT},
        )
        self.assertNotIn("<knowledge>", call["messages"][1]["content"])
        self.assertIn("花儿为什么这样红", call["messages"][1]["content"])

        timings = result["timings"]
        self.assertIn("generate_ms", timings)
        self.assertIn("total_ms", timings)
        self.assertGreaterEqual(timings["generate_ms"], 0)
        self.assertGreaterEqual(timings["total_ms"], 0)

    def test_ask_respects_disabled_general_fallback(self) -> None:
        self.build()
        result = rag.ask("花儿为什么这样红？", top_k=5)

        self.assertTrue(result["no_result"])
        self.assertFalse(result["fallback"])
        self.assertEqual(result["answer"], "")
        self.assertEqual(result["sources"], [])
        self.assertEqual(rag.client.chat_calls, [])
        self.assertIn("已禁用通用知识兜底", result["notice"])

    def test_ask_falls_back_when_hits_have_no_basis(self) -> None:
        self.build()
        rag.ALLOW_GENERAL_FALLBACK = True
        with mock.patch.object(
            rag,
            "_generate",
            side_effect=[
                "知识库中没有与该问题相关的内容。",
                "通用知识回答：检查供电和串口。",
            ],
        ) as generate:
            result = rag.ask("RFID 没有数据，怎么排查？", top_k=2)

        self.assertTrue(result["no_result"])
        self.assertTrue(result["fallback"])
        self.assertEqual(result["fallback_reason"], "no_basis")
        self.assertGreater(result["retrieved_count"], 0)
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["answer"], "通用知识回答：检查供电和串口。")
        self.assertEqual(result["guidance"], list(rag.NO_BASIS_GUIDANCE))
        self.assertEqual(result["notice"], rag.NO_BASIS_FALLBACK_NOTICE)
        self.assertEqual(generate.call_count, 2)
        second_messages = generate.call_args_list[1].args[0]
        self.assertEqual(
            second_messages[0]["content"], rag.FALLBACK_SYSTEM_PROMPT
        )
        self.assertNotIn("<knowledge>", second_messages[1]["content"])

    def test_ask_reports_no_basis_without_fallback(self) -> None:
        self.build()
        with mock.patch.object(
            rag, "_generate", return_value="资料不足，无法回答。"
        ) as generate:
            result = rag.ask("RFID 没有数据，怎么排查？", top_k=2)

        self.assertTrue(result["no_result"])
        self.assertFalse(result["fallback"])
        self.assertEqual(result["fallback_reason"], "no_basis")
        self.assertEqual(result["answer"], "")
        self.assertGreater(result["retrieved_count"], 0)
        self.assertIn("不足以支持回答", result["notice"])
        self.assertEqual(generate.call_count, 1)

    def test_looks_like_no_basis(self) -> None:
        self.assertTrue(
            rag._looks_like_no_basis("知识库中没有与该问题相关的内容。")
        )
        self.assertTrue(rag._looks_like_no_basis("NO_KB_BASIS"))
        self.assertTrue(rag._looks_like_no_basis("资料不足，无法确定型号。"))
        self.assertFalse(
            rag._looks_like_no_basis("根据手册，供电要求是 24V。[S1]")
        )

    def test_answer_prints_fallback_notice(self) -> None:
        self.build()
        rag.ALLOW_GENERAL_FALLBACK = True
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            content = rag.answer("花儿为什么这样红？", top_k=5)

        self.assertEqual(content, "测试回答 [S1]")
        printed = output.getvalue()
        self.assertIn("没有找到与该问题相关的内容", printed)
        self.assertIn(rag.FALLBACK_NOTICE, printed)
        self.assertIn("模型通用知识", printed)
        self.assertNotIn("未调用对话模型", printed)

    def test_ask_returns_timings(self) -> None:
        self.build()
        result = rag.ask("RFID 没有数据，怎么排查？", top_k=2)

        timings = result["timings"]
        for key in (
            "load_index_ms",
            "embed_ms",
            "vector_ms",
            "rerank_ms",
            "generate_ms",
            "total_ms",
        ):
            self.assertIn(key, timings)
            self.assertGreaterEqual(timings[key], 0)
        self.assertEqual(len(rag.client.chat_calls), 1)

    def test_load_index_rejects_embedding_model_mismatch(self) -> None:
        self.build()
        rag.EMBED_MODEL = "another-model"
        with self.assertRaises(SystemExit):
            rag.load_index()

    def test_load_index_rejects_truncated_index(self) -> None:
        self.build()
        index = rag.load_index()
        manifest = dict(index.manifest)
        manifest["chunks"] = index.chunks + 1
        (self.index_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        with self.assertRaises(SystemExit):
            rag.load_index()

    def test_answer_builds_context_and_reports_sources(self) -> None:
        self.build()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            content = rag.answer("RFID 没有数据，怎么排查？", top_k=2)

        self.assertEqual(content, "测试回答 [S1]")
        self.assertEqual(len(rag.client.chat_calls), 1)

        call = rag.client.chat_calls[0]
        self.assertEqual(call["model"], "fake-chat")
        self.assertEqual(call["kwargs"]["options"], {"temperature": 0})
        self.assertEqual(call["messages"][0]["role"], "system")
        user_message = call["messages"][1]["content"]
        self.assertIn("<knowledge>", user_message)
        self.assertIn("[S1]", user_message)
        self.assertIn("rfid.md", user_message)
        self.assertIn("状态：draft", user_message)

        printed = output.getvalue()
        self.assertIn("回答：", printed)
        self.assertIn("本次检索来源", printed)
        self.assertIn("[S1] rfid.md", printed)

    def test_answer_requires_chat_model(self) -> None:
        self.build()
        rag.CHAT_MODEL = ""
        with self.assertRaises(SystemExit):
            rag.answer("RFID 没有数据")


class ConfigTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.config_path = self.root / "config.toml"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write_config(self, content: str) -> None:
        self.config_path.write_text(content, encoding="utf-8")

    def test_defaults_without_config_file(self) -> None:
        missing = self.root / "missing.toml"
        with mock.patch.object(rag, "DEFAULT_CONFIG_PATH", missing):
            settings = rag.load_settings()
        self.assertEqual(settings.host, "http://127.0.0.1:11434")
        self.assertEqual(settings.embed_model, "embeddinggemma")
        self.assertEqual(settings.chunk_size, 400)
        self.assertAlmostEqual(settings.overlap_ratio, 0.10)
        self.assertAlmostEqual(settings.min_score, 0.25)
        self.assertTrue(settings.allow_general_fallback)
        self.assertEqual(settings.vector_backend, "chroma")
        self.assertEqual(settings.vector_collection, "robot_docs")
        self.assertEqual(settings.retrieval_candidate_pool, 100)
        self.assertTrue(settings.mcp_enabled)
        self.assertEqual(settings.mcp_host, "127.0.0.1")
        self.assertEqual(settings.mcp_port, 61122)
        self.assertEqual(settings.mcp_token, "")
        self.assertIsNone(settings.config_path)

    def test_load_config_and_resolve_relative_paths(self) -> None:
        self.write_config(
            "[ollama]\n"
            'host = "http://example:11434"\n'
            'embed_model = "embed-x"\n'
            'chat_model = "chat-x"\n'
            "\n"
            "[paths]\n"
            'kb_dir = "kb"\n'
            'index_dir = "index"\n'
            "\n"
            "[index]\n"
            "chunk_size = 500\n"
            "overlap_ratio = 0.2\n"
            "batch_size = 4\n"
            "\n"
            "[retrieval]\n"
            "min_score = 0.3\n"
            "min_lexical = 0.2\n"
            "semantic_only_score = 0.7\n"
            "allow_general_fallback = true\n"
            "\n"
            "[import]\n"
            "enabled = false\n"
            "max_file_bytes = 1024\n"
            "max_files_per_batch = 3\n"
            "max_batch_bytes = 4096\n"
            "max_pdf_pages = 20\n"
            "max_text_chars = 10000\n"
            "auto_reindex = false\n"
            'default_status = "draft"\n'
            'original_dir = "originals"\n'
            "\n"
            "[mcp]\n"
            "enabled = false\n"
            'host = "0.0.0.0"\n'
            "port = 62000\n"
            'token = "unit-test-token"\n'
            "max_input_chars = 5000\n"
            "max_result_chars = 9000\n"
        )
        settings = rag.load_settings(self.config_path)

        self.assertEqual(settings.config_path, self.config_path.resolve())
        self.assertEqual(settings.host, "http://example:11434")
        self.assertEqual(settings.embed_model, "embed-x")
        self.assertEqual(settings.chat_model, "chat-x")
        self.assertEqual(settings.kb_dir, self.root / "kb")
        self.assertEqual(settings.index_dir, self.root / "index")
        self.assertEqual(settings.chunk_size, 500)
        self.assertAlmostEqual(settings.overlap_ratio, 0.2)
        self.assertEqual(settings.batch_size, 4)
        self.assertAlmostEqual(settings.min_score, 0.3)
        self.assertAlmostEqual(settings.min_lexical, 0.2)
        self.assertAlmostEqual(settings.semantic_only_score, 0.7)
        self.assertTrue(settings.allow_general_fallback)
        self.assertEqual(settings.web_host, "127.0.0.1")
        self.assertEqual(settings.web_port, 8000)
        self.assertFalse(settings.import_enabled)
        self.assertEqual(settings.import_max_file_bytes, 1024)
        self.assertEqual(settings.import_max_files_per_batch, 3)
        self.assertEqual(settings.import_max_batch_bytes, 4096)
        self.assertEqual(settings.import_max_pdf_pages, 20)
        self.assertEqual(settings.import_max_text_chars, 10000)
        self.assertFalse(settings.import_auto_reindex)
        self.assertEqual(settings.import_default_status, "draft")
        self.assertEqual(settings.import_original_dir, self.root / "originals")
        self.assertFalse(settings.mcp_enabled)
        self.assertEqual(settings.mcp_host, "0.0.0.0")
        self.assertEqual(settings.mcp_port, 62000)
        self.assertEqual(settings.mcp_token, "unit-test-token")
        self.assertEqual(settings.mcp_max_input_chars, 5000)
        self.assertEqual(settings.mcp_max_result_chars, 9000)

    def test_environment_overrides_config(self) -> None:
        self.write_config(
            "[ollama]\n"
            'embed_model = "from-file"\n'
            'chat_model = "file-chat"\n'
            "\n"
            "[retrieval]\n"
            "min_score = 0.2\n"
        )
        env = {
            "EMBED_MODEL": "from-env",
            "CHAT_MODEL": "env-chat",
            "MIN_SCORE": "0.4",
            "MIN_LEXICAL": "0.3",
            "ALLOW_GENERAL_FALLBACK": "true",
            "WEB_HOST": "0.0.0.0",
            "WEB_PORT": "9001",
            "MCP_TOKEN": "env-token",
            "MCP_PORT": "61123",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            settings = rag.load_settings(self.config_path)

        self.assertEqual(settings.embed_model, "from-env")
        self.assertEqual(settings.chat_model, "env-chat")
        self.assertAlmostEqual(settings.min_score, 0.4)
        self.assertAlmostEqual(settings.min_lexical, 0.3)
        self.assertTrue(settings.allow_general_fallback)
        self.assertEqual(settings.web_host, "0.0.0.0")
        self.assertEqual(settings.web_port, 9001)
        self.assertEqual(settings.mcp_token, "env-token")
        self.assertEqual(settings.mcp_port, 61123)

    def test_unknown_key_is_rejected(self) -> None:
        self.write_config("[retrieval]\nmin_score = 0.2\ntypo_key = 1\n")
        with self.assertRaises(SystemExit):
            rag.load_settings(self.config_path)

    def test_invalid_value_is_rejected(self) -> None:
        for content in (
            "[retrieval]\nmin_score = 1.5\n",
            "[retrieval]\nallow_general_fallback = \"yes\"\n",
            "[index]\nchunk_size = 0\n",
            "[index]\noverlap_ratio = 1.5\n",
            "[index]\nbatch_size = true\n",
            "[ollama]\nhost = 123\n",
            "[web]\nport = 70000\n",
            "[import]\nenabled = \"yes\"\n",
            "[import]\nmax_file_bytes = 0\n",
            "[import]\ndefault_status = \"unknown\"\n",
            "[retrieval\n",
            "[vector]\nbackend = \"qdrant\"\n",
            "[vector]\ncollection = \"bad name\"\n",
            "[retrieval]\ncandidate_pool = 0\n",
        ):
            with self.subTest(content=content):
                self.write_config(content)
                with self.assertRaises(SystemExit):
                    rag.load_settings(self.config_path)

    def test_missing_explicit_config_is_rejected(self) -> None:
        with self.assertRaises(SystemExit):
            rag.load_settings(self.root / "nope.toml")

    def test_apply_settings_updates_module_state(self) -> None:
        settings = rag.Settings(
            config_path=None,
            host="http://127.0.0.1:11434",
            embed_model="embed-test",
            chat_model="chat-test",
            kb_dir=self.root / "kb",
            index_dir=self.root / "index",
            chunk_size=111,
            overlap_ratio=0.1,
            batch_size=3,
            min_score=0.31,
            min_lexical=0.11,
            semantic_only_score=0.71,
            allow_general_fallback=True,
            web_host="127.0.0.1",
            web_port=8123,
            import_enabled=True,
            import_max_file_bytes=1024,
            import_max_files_per_batch=2,
            import_max_batch_bytes=2048,
            import_max_pdf_pages=10,
            import_max_text_chars=5000,
            import_auto_reindex=False,
            import_default_status="draft",
            import_original_dir=self.root / "imports",
        )
        original = {
            "HOST": rag.HOST,
            "EMBED_MODEL": rag.EMBED_MODEL,
            "CHAT_MODEL": rag.CHAT_MODEL,
            "KB_DIR": rag.KB_DIR,
            "INDEX_DIR": rag.INDEX_DIR,
            "CHUNK_SIZE": rag.CHUNK_SIZE,
            "OVERLAP_RATIO": rag.OVERLAP_RATIO,
            "BATCH_SIZE": rag.BATCH_SIZE,
            "MIN_SCORE": rag.MIN_SCORE,
            "MIN_LEXICAL": rag.MIN_LEXICAL,
            "SEMANTIC_ONLY_SCORE": rag.SEMANTIC_ONLY_SCORE,
            "ALLOW_GENERAL_FALLBACK": rag.ALLOW_GENERAL_FALLBACK,
            "WEB_HOST": rag.WEB_HOST,
            "WEB_PORT": rag.WEB_PORT,
            "client": rag.client,
        }
        try:
            rag.apply_settings(settings)
            self.assertEqual(rag.EMBED_MODEL, "embed-test")
            self.assertEqual(rag.CHUNK_SIZE, 111)
            self.assertAlmostEqual(rag.MIN_SCORE, 0.31)
            self.assertTrue(rag.ALLOW_GENERAL_FALLBACK)
            self.assertEqual(rag.IMPORT_MAX_FILES_PER_BATCH, 2)
            self.assertEqual(rag.IMPORT_DEFAULT_STATUS, "draft")
            self.assertEqual(rag.WEB_HOST, "127.0.0.1")
            self.assertEqual(rag.WEB_PORT, 8123)
            self.assertEqual(rag.VECTOR_BACKEND, "chroma")
            self.assertEqual(rag.VECTOR_COLLECTION, "robot_docs")
            self.assertEqual(rag.RETRIEVAL_CANDIDATE_POOL, 100)
            self.assertIsNot(rag.client, original["client"])
        finally:
            for name, value in original.items():
                setattr(rag, name, value)


if __name__ == "__main__":
    unittest.main()
