"""温层 SQLite 存储测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src import storage


def chunk(
    doc_id: str,
    source: str,
    ordinal: int,
    text: str,
    *,
    start_line: int = 1,
    end_line: int = 5,
) -> dict:
    return {
        "doc_id": doc_id,
        "source": source,
        "ordinal": ordinal,
        "start_line": start_line,
        "end_line": end_line,
        "page_start": 1,
        "page_end": 2,
        "status": "draft",
        "category": "manual",
        "created_at": "2026-10-29T00:00:00+00:00",
        "text": text,
    }


class WarmStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.path = self.root / "warm" / "chunks_test.db"
        storage.create_warm_store(
            self.path,
            [
                chunk("doc-1", "manual/a.md", 0, "第一段原文"),
                chunk(
                    "doc-2",
                    "manual/a.md",
                    1,
                    "第二段原文",
                    start_line=6,
                    end_line=12,
                ),
                chunk("doc-3", "notes/b.md", 2, "另一篇文档"),
            ],
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_count_and_fetch_by_doc_id(self) -> None:
        store = storage.WarmStore(self.path)

        self.assertEqual(store.count(), 3)
        rows = store.fetch(["doc-1", "doc-3", "missing"])
        self.assertEqual(set(rows), {"doc-1", "doc-3"})
        self.assertEqual(rows["doc-1"]["text"], "第一段原文")
        self.assertEqual(rows["doc-1"]["source"], "manual/a.md")
        self.assertEqual(rows["doc-1"]["start_line"], 1)
        self.assertEqual(rows["doc-1"]["page_end"], 2)
        self.assertEqual(rows["doc-1"]["status"], "draft")
        self.assertNotIn("missing", rows)

    def test_catalog_groups_sources(self) -> None:
        catalog = {
            item["source"]: item
            for item in storage.WarmStore(self.path).catalog()
        }

        self.assertEqual(set(catalog), {"manual/a.md", "notes/b.md"})
        self.assertEqual(catalog["manual/a.md"]["chunks"], 2)
        self.assertEqual(catalog["manual/a.md"]["lines"], 12)
        self.assertEqual(catalog["notes/b.md"]["chunks"], 1)

    def test_has_source(self) -> None:
        store = storage.WarmStore(self.path)

        self.assertTrue(store.has_source("manual/a.md"))
        self.assertFalse(store.has_source("manual/missing.md"))

    def test_cleanup_keeps_active_store(self) -> None:
        old = self.root / "warm" / "chunks_old.db"
        old.write_bytes(self.path.read_bytes())
        temp = self.root / "warm" / ".chunks_new.db.abc.tmp"
        temp.write_bytes(b"tmp")

        storage.cleanup_warm_stores(
            self.path.parent, keep=self.path.name
        )

        self.assertTrue(self.path.is_file())
        self.assertFalse(old.exists())
        self.assertFalse(temp.exists())

    def test_missing_store_raises(self) -> None:
        store = storage.WarmStore(self.root / "missing.db")
        with self.assertRaises(FileNotFoundError):
            store.count()


if __name__ == "__main__":
    unittest.main()
