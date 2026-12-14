"""流式上传：边读边写、边算 SHA-256，不把整份 PDF 放进内存。"""

from __future__ import annotations

from typing import Optional

from fastapi import UploadFile

try:
    from ....src import importers as importers_module
    from ....src import ingest as ingest_module
except ImportError:  # pragma: no cover - 包内导入
    from src import importers as importers_module  # type: ignore
    from src import ingest as ingest_module  # type: ignore

READ_CHUNK_BYTES = 1024 * 1024


async def stage_upload(
    upload: UploadFile,
    *,
    final: bool,
    max_file_bytes: int,
    max_pdf_bytes: Optional[int] = None,
) -> ingest_module.StagedUpload:
    """把 UploadFile 流式写入磁盘并计算摘要。

    ``final=False`` 用于预览：文件写到 tmp 目录，调用方负责删除。
    ``final=True`` 用于正式导入：文件写到 uploads/{document_id}/source.*。
    """
    filename = upload.filename or "未命名文件"
    original = importers_module.validate_filename(filename)
    limit = (
        int(max_pdf_bytes)
        if max_pdf_bytes is not None
        and original.lower().endswith(".pdf")
        else int(max_file_bytes)
    )
    session = ingest_module.UploadSession(
        original,
        final=final,
        max_bytes=limit,
    )
    try:
        with session:
            while True:
                chunk = await upload.read(READ_CHUNK_BYTES)
                if not chunk:
                    break
                session.write(chunk)
        return session.finalize()
    except BaseException:
        session.abort()
        raise


def cleanup_staged(items: list[ingest_module.StagedUpload]) -> None:
    for item in items:
        item.cleanup()
