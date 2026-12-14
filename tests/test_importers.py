"""文档导入转换测试。

不访问 Ollama，也不依赖外部 Office/PDF 工具：
DOCX 用 python-docx 动态生成，PDF 用最小合法 PDF 字节串构造。
"""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from docx import Document
from pypdf import PdfWriter

from src import importers


def make_pdf(text: str = "RFID troubleshooting: check serial port and power.") -> bytes:
    """生成一个只包含一行文本的最小 PDF。"""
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


def make_docx() -> bytes:
    buffer = io.BytesIO()
    document = Document()
    document.add_heading("RFID 排查", level=1)
    document.add_paragraph("先检查串口和供电。")
    document.add_paragraph("日志使用 journalctl 查看。", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "项目"
    table.cell(0, 1).text = "值"
    table.cell(1, 0).text = "波特率"
    table.cell(1, 1).text = "115200"
    document.save(buffer)
    return buffer.getvalue()


class ImportersTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.kb_dir = self.root / "kb"
        self.kb_dir.mkdir()
        self.original_dir = self.root / "originals"

        self.original = {
            "KB_DIR": importers.KB_DIR,
            "ORIGINAL_DIR": importers.ORIGINAL_DIR,
            "MAX_FILE_BYTES": importers.MAX_FILE_BYTES,
            "MAX_FILES_PER_BATCH": importers.MAX_FILES_PER_BATCH,
            "MAX_BATCH_BYTES": importers.MAX_BATCH_BYTES,
            "MAX_PDF_PAGES": importers.MAX_PDF_PAGES,
            "MAX_TEXT_CHARS": importers.MAX_TEXT_CHARS,
            "AUTO_REINDEX": importers.AUTO_REINDEX,
            "DEFAULT_STATUS": importers.DEFAULT_STATUS,
            "ENABLED": importers.ENABLED,
        }
        importers.configure(
            enabled=True,
            kb_dir=self.kb_dir,
            original_dir=self.original_dir,
        )

    def tearDown(self) -> None:
        for name, value in self.original.items():
            setattr(importers, name, value)
        self.temp_dir.cleanup()

    def test_prepare_text_supports_utf8_and_gb18030(self) -> None:
        prepared = importers.prepare_import(
            "排查笔记.txt", "RFID 没有数据\n先检查串口".encode("utf-8")
        )
        self.assertEqual(prepared["title"], "排查笔记")
        self.assertEqual(prepared["status"], "unmarked")
        self.assertIn("RFID 没有数据", prepared["markdown"])
        self.assertIn("status: unmarked", prepared["markdown"])

        gb = importers.prepare_import(
            "旧编码.txt", "RFID 读不到数据".encode("gb18030")
        )
        self.assertIn("RFID 读不到数据", gb["markdown"])
        self.assertTrue(any("GB18030" in item for item in gb["warnings"]))

    def test_prepare_markdown_replaces_original_front_matter(self) -> None:
        source = (
            "---\n"
            "title: 旧标题\n"
            "status: verified\n"
            "tags: [old]\n"
            "---\n\n"
            "# 新正文\n\n"
            "RFID 排查。\n"
        ).encode("utf-8")
        prepared = importers.prepare_import("笔记.md", source, tags="new")
        markdown = prepared["markdown"]
        self.assertEqual(markdown.count("---"), 2)
        self.assertNotIn("旧标题", markdown)
        self.assertNotIn("status: verified", markdown)
        self.assertIn('tags: ["new"]', markdown)
        self.assertIn("# 新正文", markdown)
        self.assertTrue(
            any("front matter" in item for item in prepared["warnings"])
        )

    def test_prepare_rejects_binary_and_unsupported(self) -> None:
        with self.assertRaises(importers.IngestError) as binary:
            importers.prepare_import("bad.txt", b"\x00\x01\x02\x03")
        self.assertEqual(binary.exception.code, "decode_failed")

        with self.assertRaises(importers.IngestError) as legacy:
            importers.prepare_import("old.doc", b"\xd0\xcf\x11\xe0rest")
        self.assertEqual(legacy.exception.code, "unsupported_format")
        self.assertIn("docx", str(legacy.exception))

        with self.assertRaises(importers.IngestError) as wrong:
            importers.prepare_import("fake.pdf", b"not a pdf")
        self.assertEqual(wrong.exception.code, "format_mismatch")

        with self.assertRaises(importers.IngestError) as broken_docx:
            importers.prepare_import("broken.docx", b"PK\x03\x04broken")
        self.assertEqual(broken_docx.exception.code, "docx_invalid")

    def test_prepare_docx_keeps_headings_lists_and_tables(self) -> None:
        prepared = importers.prepare_import(
            "RFID 手册.docx",
            make_docx(),
            status="draft",
            tags="rfid, 排查, rfid",
            category="troubleshooting",
        )
        markdown = prepared["markdown"]
        self.assertIn("# RFID 排查", markdown)
        self.assertIn("- 日志使用 journalctl 查看。", markdown)
        self.assertIn("| 波特率 | 115200 |", markdown)
        self.assertIn("status: draft", markdown)
        self.assertIn('tags: ["rfid", "排查"]', markdown)
        self.assertIn('category: "troubleshooting"', markdown)
        self.assertEqual(prepared["format"], ".docx")

    def test_prepare_pdf_extracts_text_and_rejects_blank(self) -> None:
        prepared = importers.prepare_import("rfid.pdf", make_pdf())
        self.assertIn("RFID troubleshooting", prepared["markdown"])
        self.assertEqual(prepared["pages"], 1)
        self.assertEqual(prepared["format"], ".pdf")

        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(buffer)
        with self.assertRaises(importers.IngestError) as blank:
            importers.prepare_import("scan.pdf", buffer.getvalue())
        self.assertEqual(blank.exception.code, "pdf_no_text")
        self.assertIn("OCR", str(blank.exception))

        # 导入预览允许文字层为空的扫描 PDF，避免用户还没选 OCR 就被拦截。
        preview = importers.prepare_import(
            "scan.pdf", buffer.getvalue(), allow_no_text=True
        )
        self.assertTrue(preview["ocr_pending"])
        self.assertEqual(preview["pages"], 1)
        self.assertTrue(
            any("导入时" in item for item in preview["warnings"])
        )

    def test_prepare_pdf_with_ocr_keeps_page_records_and_artifacts(self) -> None:
        primary = {
            "page_number": 1,
            "method": "compare",
            "model": "glm-ocr:latest",
            "engine": "glm-ocr:latest",
            "text": "# 雷达手册\n\n供电：24V。",
            "status": "succeeded",
            "elapsed_ms": 120,
            "error": "",
            "alternatives": [
                {
                    "page_number": 1,
                    "method": "compare",
                    "model": "lightonocr-3-1b:latest",
                    "engine": "lightonocr-3-1b:latest",
                    "text": "# 雷达手册\n\n供电：24 V。",
                    "status": "succeeded",
                    "elapsed_ms": 210,
                    "error": "",
                }
            ],
            "comparison": {
                "primary_model": "glm-ocr:latest",
                "secondary_model": "lightonocr-3-1b:latest",
                "identical": False,
                "note": "需要人工核对",
            },
        }
        data = make_pdf()
        with mock.patch.object(
            importers.ocr_module, "process_pdf", return_value=[primary]
        ) as process_pdf:
            prepared = importers.prepare_import(
                "雷达.pdf", data, ocr_mode="compare", ocr_pages="1"
            )

        process_pdf.assert_called_once()
        self.assertIn("<!-- 第 1 页 -->", prepared["markdown"])
        self.assertIn("供电：24V", prepared["markdown"])
        self.assertEqual(prepared["ocr"]["compare_pages"], 1)
        self.assertEqual(prepared["ocr"]["differences"], 1)
        self.assertTrue(
            any("不一致" in item for item in prepared["warnings"])
        )

        result = importers.commit_import(prepared, data)
        pages_dir = Path(result["pages_dir"])
        self.assertTrue((pages_dir / "pages" / "0001.md").is_file())
        self.assertTrue(
            (
                pages_dir
                / "pages"
                / "0001-lightonocr-3-1b-latest.md"
            ).is_file()
        )
        metadata = json.loads(
            (pages_dir / "pages.json").read_text(encoding="utf-8")
        )
        self.assertEqual(metadata[0]["page_number"], 1)
        self.assertEqual(metadata[0]["method"], "compare")
        self.assertEqual(metadata[0]["text_path"], "pages/0001.md")
        self.assertEqual(len(metadata[0]["alternatives"]), 1)

    def test_prepare_pdf_from_path_does_not_require_bytes(self) -> None:
        source = self.root / "source.pdf"
        source.write_bytes(make_pdf("RFID from disk path."))
        prepared = importers.prepare_import_file(
            source, "从磁盘解析.pdf"
        )
        self.assertIn("RFID from disk path", prepared["markdown"])
        self.assertEqual(prepared["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
        self.assertEqual(prepared["size"], source.stat().st_size)

    def test_prepare_rejects_encrypted_pdf(self) -> None:
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.encrypt("secret")
        writer.write(buffer)

        with self.assertRaises(importers.IngestError) as encrypted:
            importers.prepare_import("secret.pdf", buffer.getvalue())
        self.assertEqual(encrypted.exception.code, "pdf_encrypted")

    def test_size_and_status_limits(self) -> None:
        importers.configure(max_file_bytes=10)
        with self.assertRaises(importers.IngestError) as too_large:
            importers.prepare_import("big.txt", b"x" * 11)
        self.assertEqual(too_large.exception.code, "too_large")

        with self.assertRaises(importers.IngestError) as status:
            importers.prepare_import("a.txt", b"hello", status="unknown")
        self.assertEqual(status.exception.code, "invalid_options")

    def test_truncates_long_text(self) -> None:
        importers.configure(max_text_chars=10)
        prepared = importers.prepare_import("long.txt", b"a" * 50)
        self.assertEqual(prepared["chars"], 10)
        self.assertTrue(
            any("截断" in item for item in prepared["warnings"])
        )

    def test_commit_writes_markdown_and_deduplicates(self) -> None:
        prepared = importers.prepare_import(
            "../../危险 名称.txt", "RFID 排查正文".encode("utf-8")
        )
        result = importers.commit_import(prepared, "RFID 排查正文".encode("utf-8"))

        self.assertFalse(result["duplicate"])
        self.assertTrue(result["source"].startswith("imports/"))
        target = self.kb_dir / result["source"]
        self.assertTrue(target.is_file())
        self.assertNotIn("..", result["source"])

        content = target.read_text(encoding="utf-8")
        self.assertIn("# 危险 名称", content)
        self.assertIn("content_sha256:", content)

        again = importers.commit_import(prepared, "RFID 排查正文".encode("utf-8"))
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["source"], result["source"])

        originals = list(self.original_dir.rglob("*.txt"))
        self.assertEqual(len(originals), 1, "原始文件应只备份一次")

        manifest = json.loads(
            (self.original_dir / "imports.json").read_text(encoding="utf-8")
        )
        self.assertIn(prepared["sha256"], manifest)

    def test_commit_replaces_same_source_for_new_version(self) -> None:
        first = importers.prepare_import(
            "manual.txt", "第一版：RFID 供电检查".encode("utf-8")
        )
        first_result = importers.commit_import(
            first, "第一版：RFID 供电检查".encode("utf-8")
        )
        source = first_result["source"]

        second = importers.prepare_import(
            "manual.txt", "第二版：RFID 先检查串口".encode("utf-8")
        )
        second_result = importers.commit_import(
            second,
            "第二版：RFID 先检查串口".encode("utf-8"),
            target_source=source,
            document_id="doc_new",
        )
        self.assertFalse(second_result["duplicate"])
        self.assertEqual(second_result["source"], source)
        self.assertIn(
            "第二版",
            (self.kb_dir / source).read_text(encoding="utf-8"),
        )

        manifest = json.loads(
            (self.original_dir / "imports.json").read_text(encoding="utf-8")
        )
        matching = [
            entry
            for entry in manifest.values()
            if entry.get("source") == source
        ]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["document_id"], "doc_new")

    def test_commit_creates_missing_kb_dir(self) -> None:
        new_kb = self.root / "new-kb"
        importers.configure(kb_dir=new_kb, original_dir=self.original_dir)
        prepared = importers.prepare_import("bootstrap.txt", b"bootstrap content")
        result = importers.commit_import(prepared, b"bootstrap content")

        self.assertFalse(result["duplicate"])
        self.assertTrue((new_kb / result["source"]).is_file())

    def test_capabilities_and_tags(self) -> None:
        caps = importers.get_capabilities()
        self.assertTrue(caps["enabled"])
        extensions = {item["extension"] for item in caps["formats"]}
        self.assertTrue({".pdf", ".docx", ".txt", ".doc"} <= extensions)
        legacy = next(item for item in caps["formats"] if item["extension"] == ".doc")
        self.assertFalse(legacy["available"])
        self.assertEqual(importers.parse_tags(" a, b，a  c "), ["a", "b", "c"])


if __name__ == "__main__":
    unittest.main()
