"""Tev1 System One 分类适配层测试，不访问真实 Ollama。"""

from __future__ import annotations

import unittest
from unittest import mock

from src import classify


class FakeResponse:
    def __init__(self, status_code: int, payload=None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


class ClassifyTestCase(unittest.TestCase):
    def test_classify_document_maps_systemone_response(self) -> None:
        payload = {
            "answers": {
                "category": {
                    "type": "choice",
                    "choice": "communication_protocol",
                    "probabilities": {
                        "communication_protocol": 0.82,
                        "hardware_manual": 0.1,
                        "other": 0.08,
                    },
                    "confidence": 0.71,
                }
            }
        }
        with mock.patch.object(
            classify.httpx, "post", return_value=FakeResponse(200, payload)
        ) as post:
            result = classify.classify_document(
                "雷达串口协议", "默认波特率 115200，寄存器地址 0x10。"
            )

        self.assertEqual(result["category"], "communication_protocol")
        self.assertEqual(result["label"], "通信协议")
        self.assertTrue(result["requires_confirmation"])
        request = post.call_args
        self.assertIn("/v1/systemone", request.args[0])
        body = request.kwargs["json"]
        self.assertEqual(body["model"], classify.MODEL)
        self.assertIn("category", body["questions"])

    def test_missing_model_returns_clear_error(self) -> None:
        with mock.patch.object(
            classify.httpx,
            "post",
            return_value=FakeResponse(404, text="model not found"),
        ):
            with self.assertRaises(classify.ClassifyError) as missing:
                classify.classify_document("标题", "正文")

        self.assertEqual(missing.exception.code, "classify_model_missing")

    def test_unknown_choice_is_rejected(self) -> None:
        payload = {
            "answers": {
                "category": {
                    "choice": "not-a-category",
                    "probabilities": {},
                    "confidence": 0.9,
                }
            }
        }
        with mock.patch.object(
            classify.httpx, "post", return_value=FakeResponse(200, payload)
        ):
            with self.assertRaises(classify.ClassifyError):
                classify.classify_document("标题", "正文")


if __name__ == "__main__":
    unittest.main()
