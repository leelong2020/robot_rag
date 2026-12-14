"""OCR 逐页处理测试，不访问 Ollama 或真实 PDF 渲染器。"""

from __future__ import annotations

import unittest
from unittest import mock

from src import ocr


class OcrTestCase(unittest.TestCase):
    def test_parse_page_selection(self) -> None:
        self.assertIsNone(ocr.parse_page_selection("", 10))
        self.assertEqual(ocr.parse_page_selection("3,7-9", 10), [3, 7, 8, 9])
        self.assertEqual(ocr.parse_page_selection("9-7", 10), [7, 8, 9])
        self.assertEqual(ocr.parse_page_selection("1，2、4", 10), [1, 2, 4])

    def test_parse_page_selection_rejects_invalid(self) -> None:
        with self.assertRaises(ocr.OcrError) as invalid:
            ocr.parse_page_selection("abc", 10)
        self.assertEqual(invalid.exception.code, "invalid_pages")

        with self.assertRaises(ocr.OcrError):
            ocr.parse_page_selection("11", 10)

    def test_auto_mode_uses_text_layer_and_ocr_only_for_sparse_pages(self) -> None:
        page_texts = [
            "这一页有足够的文字层内容，不需要调用 OCR。" * 2,
            "",
        ]
        with mock.patch.object(ocr, "render_page", return_value=b"png"), mock.patch.object(
            ocr, "ocr_image", return_value="# 扫描页\n\n识别结果"
        ) as ocr_image:
            records = ocr.process_pdf(b"%PDF", page_texts, mode="auto")

        self.assertEqual(records[0]["method"], "text")
        self.assertEqual(records[1]["method"], "ocr")
        self.assertEqual(records[1]["status"], "succeeded")
        self.assertEqual(ocr_image.call_count, 1)

    def test_ocr_mode_respects_selected_pages(self) -> None:
        page_texts = ["first page text " * 5, "second page text " * 5]
        with mock.patch.object(
            ocr, "render_page", return_value=b"png"
        ), mock.patch.object(ocr, "ocr_image", return_value="识别文本"):
            records = ocr.process_pdf(
                b"%PDF", page_texts, mode="ocr", pages="2"
            )

        self.assertEqual(records[0]["method"], "text")
        self.assertEqual(records[1]["method"], "ocr")

    def test_compare_mode_keeps_both_outputs(self) -> None:
        with mock.patch.object(
            ocr, "render_page", return_value=b"png"
        ), mock.patch.object(
            ocr, "ocr_image", side_effect=["glm 输出", "lighton 输出"]
        ):
            records = ocr.process_pdf(
                b"%PDF", ["", ""], mode="compare", pages="1"
            )

        record = records[0]
        self.assertEqual(record["method"], "compare")
        self.assertEqual(record["text"], "glm 输出")
        self.assertEqual(len(record["alternatives"]), 1)
        self.assertEqual(record["alternatives"][0]["text"], "lighton 输出")
        self.assertIs(record["comparison"]["identical"], False)
        self.assertIn("第 1 页", ocr.page_markdown(record))

    def test_process_pdf_reuses_checkpointed_pages(self) -> None:
        existing = {
            1: {
                "page_number": 1,
                "method": "ocr",
                "model": "glm-ocr:latest",
                "engine": "glm-ocr:latest",
                "text": "断点里已缓存的文本",
                "status": "succeeded",
                "elapsed_ms": 10,
                "error": "",
                "alternatives": [],
            }
        }
        with mock.patch.object(
            ocr, "render_page", return_value=b"png"
        ), mock.patch.object(
            ocr, "ocr_image", return_value="第二页识别结果"
        ) as ocr_image:
            records = ocr.process_pdf(
                b"%PDF",
                ["", ""],
                mode="ocr",
                pages="1-2",
                existing=existing,
            )

        self.assertEqual(records[0]["text"], "断点里已缓存的文本")
        self.assertEqual(records[1]["text"], "第二页识别结果")
        self.assertEqual(ocr_image.call_count, 1)

    def test_compare_limit_is_enforced(self) -> None:
        with mock.patch.object(ocr, "MAX_COMPARE_PAGES", 1):
            with self.assertRaises(ocr.OcrError) as too_many:
                ocr.process_pdf(
                    b"%PDF", ["", "", ""], mode="compare", pages="1-2"
                )
        self.assertEqual(
            too_many.exception.code, "too_many_compare_pages"
        )


if __name__ == "__main__":
    unittest.main()
