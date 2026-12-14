"""上传会话、任务状态和逐页断点测试。"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from src import ingest


class IngestStorageTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "ingest"
        self.original_root = ingest.ROOT
        self.original_db = ingest._DB_INITIALIZED.copy()
        ingest.configure(self.root)

    def tearDown(self) -> None:
        ingest._DB_INITIALIZED.clear()
        ingest._DB_INITIALIZED.update(self.original_db)
        ingest.ROOT = self.original_root
        self.temp_dir.cleanup()

    def test_stream_upload_hashes_and_atomically_moves_file(self) -> None:
        payload = b"%PDF-1.4\nstream"
        staged = ingest.stage_stream(
            [payload[:5], payload[5:]],
            "机器人 手册.pdf",
            max_bytes=1024,
        )

        self.assertEqual(staged.size, len(payload))
        self.assertEqual(
            staged.digest, hashlib.sha256(payload).hexdigest()
        )
        self.assertTrue(staged.path.is_file())
        self.assertEqual(staged.path.name, "source.pdf")
        self.assertFalse(staged.path.with_suffix(".pdf.part").exists())
        self.assertEqual(staged.path.read_bytes(), payload)
        self.assertIn(staged.document_id, str(staged.path.parent))

    def test_upload_rejects_bad_magic_and_cleans_temporary_file(self) -> None:
        with self.assertRaises(ingest.IngestStorageError) as wrong:
            ingest.stage_stream([b"not a pdf"], "fake.pdf", max_bytes=1024)
        self.assertEqual(wrong.exception.code, "format_mismatch")

        upload_dir = self.root / ingest.UPLOAD_SUBDIR
        leftovers = list(upload_dir.rglob("*")) if upload_dir.exists() else []
        self.assertEqual(leftovers, [])

    def test_upload_rejects_oversize_mid_stream(self) -> None:
        with self.assertRaises(ingest.IngestStorageError) as too_large:
            ingest.stage_stream(
                [b"%PDF-1.4", b"x" * 100],
                "big.pdf",
                max_bytes=20,
            )
        self.assertEqual(too_large.exception.code, "too_large")
        final_dir = self.root / ingest.UPLOAD_SUBDIR
        self.assertFalse(any(final_dir.rglob("source.pdf")))

    def test_task_lifecycle_and_recovery(self) -> None:
        task = ingest.create_task(
            batch_id="batch_1",
            document_id="doc_1",
            filename="manual.pdf",
            file_hash="abc",
            file_size=10,
            storage_path="/tmp/manual.pdf",
            options={"ocr_mode": "auto"},
        )
        self.assertEqual(task["status"], "queued")
        self.assertEqual(task["options"]["ocr_mode"], "auto")

        claimed = ingest.claim_next_task()
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["status"], "running")
        self.assertEqual(claimed["stage"], "validating")

        ingest.update_task(
            task["id"],
            stage="parsing",
            progress=42.5,
            parsed_pages=3,
            total_pages=10,
        )
        updated = ingest.get_task(task["id"])
        self.assertEqual(updated["progress"], 42.5)
        self.assertEqual(updated["parsed_pages"], 3)

        self.assertEqual(ingest.recover_tasks(), 1)
        recovered = ingest.get_task(task["id"])
        self.assertEqual(recovered["status"], "queued")
        self.assertIn("服务已重启", recovered["error_message"])

    def test_chunked_upload_is_idempotent_and_completes(self) -> None:
        original_min = ingest.MIN_CHUNK_SIZE
        ingest.MIN_CHUNK_SIZE = 4
        try:
            session = ingest.create_upload_session(
                "manual.txt",
                10,
                chunk_size=4,
                max_bytes=1024,
            )
            self.assertEqual(session["total_chunks"], 3)
            self.assertEqual(session["chunk_size"], 4)

            ingest.save_upload_part(session["id"], 0, [b"abcd"])
            ingest.save_upload_part(session["id"], 1, [b"efgh"])
            # 重复提交同一分片是幂等的。
            ingest.save_upload_part(session["id"], 1, [b"efgh"])

            progress = ingest.upload_progress(session["id"])
            self.assertEqual(progress["uploaded_chunks"], [0, 1])
            self.assertEqual(progress["missing_chunks"], [2])

            with self.assertRaises(ingest.IngestStorageError) as incomplete:
                ingest.complete_upload_session(session["id"])
            self.assertEqual(incomplete.exception.code, "upload_incomplete")

            ingest.save_upload_part(session["id"], 2, [b"ij"])
            staged = ingest.complete_upload_session(session["id"])
            self.assertEqual(staged.size, 10)
            self.assertEqual(staged.path.read_bytes(), b"abcdefghij")
            self.assertEqual(
                staged.digest, hashlib.sha256(b"abcdefghij").hexdigest()
            )
            self.assertEqual(staged.path.name, "source.txt")

            again = ingest.complete_upload_session(session["id"])
            self.assertEqual(again.digest, staged.digest)
        finally:
            ingest.MIN_CHUNK_SIZE = original_min

    def test_chunked_upload_rejects_bad_part_size(self) -> None:
        original_min = ingest.MIN_CHUNK_SIZE
        ingest.MIN_CHUNK_SIZE = 4
        try:
            session = ingest.create_upload_session(
                "manual.txt", 10, chunk_size=4, max_bytes=1024
            )
            with self.assertRaises(ingest.IngestStorageError) as too_big:
                ingest.save_upload_part(session["id"], 0, [b"abcdefgh"])
            self.assertEqual(too_big.exception.code, "invalid_part")

            with self.assertRaises(ingest.IngestStorageError) as too_small:
                ingest.save_upload_part(session["id"], 0, [b"ab"])
            self.assertEqual(too_small.exception.code, "invalid_part")
        finally:
            ingest.MIN_CHUNK_SIZE = original_min

    def test_page_checkpoint_roundtrip_and_cleanup(self) -> None:
        path = ingest.checkpoint_path("doc_1", "task_1")
        ingest.write_json_atomic(path.with_suffix(".json"), {"signature": "abc"})
        ingest.append_page_checkpoint(
            path,
            {
                "page_number": 1,
                "method": "ocr",
                "text": "第一页",
                "status": "succeeded",
            },
        )
        ingest.append_page_checkpoint(
            path,
            {
                "page_number": 1,
                "method": "ocr",
                "text": "第一页（覆盖）",
                "status": "succeeded",
            },
        )
        records = ingest.read_page_checkpoint(path)
        self.assertEqual(records[1]["text"], "第一页（覆盖）")

        ingest.cleanup_checkpoint("doc_1", "task_1")
        self.assertFalse(path.exists())
        self.assertFalse(path.with_suffix(".json").exists())


if __name__ == "__main__":
    unittest.main()
