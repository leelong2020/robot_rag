"""PDF 页面 OCR 与双引擎对比。

设计目标：
  - 有文字层的页面优先直接提取，扫描页才调用 OCR（auto）；
  - 支持逐页 OCR（ocr）和指定页双引擎对比（compare）；
  - 每页保留页码、引擎、耗时和状态，便于后续页码引用与人工核对。

渲染优先使用 PyMuPDF（可选依赖），否则回退到系统命令 pdftoppm。
OCR 通过 Ollama 的聊天接口传入页面图片，模型需支持图片输入。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
)

from ollama import Client

try:
    from .inference import inference_slot
except ImportError:  # pragma: no cover - 直接执行脚本时走这里
    from inference import inference_slot

DEFAULT_MODES = ("off", "auto", "ocr", "compare")
PAGE_MARKER_RE = re.compile(
    r"^\s*<!--\s*第\s*(\d+)\s*页(?:\s*[·:：].*?)?\s*-->\s*$"
)

OCR_PROMPT = """你是一个精确的文档 OCR 引擎。请把图片中的整页内容转写为 Markdown。

要求：
1. 保留标题层级、列表、段落和阅读顺序；双栏页面先完整输出左栏，再输出右栏。
2. 表格必须转成 Markdown 表格，保持行列关系。
3. 数字、型号、单位、引脚、寄存器地址、命令和代码必须逐字保留，不要改写或补全。
4. 无法辨认的内容用 [无法辨认] 标记，不要猜测。
5. 图片、示意图和照片用 [图片：简短描述] 占位，不要推测图中文字。
6. 只输出 Markdown 正文，不要添加解释、前言或代码围栏。
"""

ENABLED = True
HOST = "http://127.0.0.1:11434"
PRIMARY_MODEL = "glm-ocr:latest"
SECONDARY_MODEL = "richardyoung/lightonocr-3-1b:latest"
DEFAULT_MODE = "auto"
DPI = 150
MIN_PAGE_CHARS = 40
MAX_PAGES = 50
MAX_COMPARE_PAGES = 10
TIMEOUT_SECONDS = 180.0
KEEP_ALIVE = "5m"
MAX_OCR_CHARS = 200_000


class OcrError(ValueError):
    """可预期的 OCR 失败，携带给前端展示的错误码。"""

    def __init__(self, message: str, code: str = "ocr_failed") -> None:
        super().__init__(message)
        self.code = code


def configure(
    *,
    enabled: Optional[bool] = None,
    host: Optional[str] = None,
    primary_model: Optional[str] = None,
    secondary_model: Optional[str] = None,
    default_mode: Optional[str] = None,
    dpi: Optional[int] = None,
    min_page_chars: Optional[int] = None,
    max_pages: Optional[int] = None,
    max_compare_pages: Optional[int] = None,
    timeout_seconds: Optional[float] = None,
    keep_alive: Optional[str] = None,
) -> None:
    """由 Web 入口注入配置；未传的项保持默认值。"""
    global ENABLED, HOST, PRIMARY_MODEL, SECONDARY_MODEL, DEFAULT_MODE
    global DPI, MIN_PAGE_CHARS, MAX_PAGES, MAX_COMPARE_PAGES
    global TIMEOUT_SECONDS, KEEP_ALIVE

    if enabled is not None:
        ENABLED = bool(enabled)
    if host is not None:
        HOST = str(host)
    if primary_model is not None:
        PRIMARY_MODEL = str(primary_model)
    if secondary_model is not None:
        SECONDARY_MODEL = str(secondary_model)
    if default_mode is not None:
        if default_mode not in DEFAULT_MODES:
            raise ValueError(f"未知 OCR 模式：{default_mode}")
        DEFAULT_MODE = default_mode
    if dpi is not None:
        DPI = int(dpi)
    if min_page_chars is not None:
        MIN_PAGE_CHARS = int(min_page_chars)
    if max_pages is not None:
        MAX_PAGES = int(max_pages)
    if max_compare_pages is not None:
        MAX_COMPARE_PAGES = int(max_compare_pages)
    if timeout_seconds is not None:
        TIMEOUT_SECONDS = float(timeout_seconds)
    if keep_alive is not None:
        KEEP_ALIVE = str(keep_alive)


def _renderer() -> tuple[str, str]:
    """返回 (可用渲染器, 配置提示)。"""
    try:
        import fitz  # noqa: F401

        return "pymupdf", ""
    except ImportError:
        pass
    if shutil.which("pdftoppm"):
        return "pdftoppm", ""
    return "", (
        "没有可用的 PDF 页面渲染器：请安装可选依赖 PyMuPDF "
        "（uv sync --extra ocr）或系统工具 poppler-utils（pdftoppm）。"
    )


def get_capabilities() -> Dict[str, Any]:
    renderer, hint = _renderer()
    return {
        "enabled": ENABLED,
        "modes": list(DEFAULT_MODES),
        "default_mode": DEFAULT_MODE,
        "primary_model": PRIMARY_MODEL,
        "secondary_model": SECONDARY_MODEL,
        "dpi": DPI,
        "min_page_chars": MIN_PAGE_CHARS,
        "max_pages": MAX_PAGES,
        "max_compare_pages": MAX_COMPARE_PAGES,
        "renderer": renderer,
        "renderer_hint": hint,
    }


def parse_page_selection(raw: Any, page_count: int) -> Optional[List[int]]:
    """解析 "3,7-9" 形式的页码；空值返回 None 表示全部页面。"""
    if raw is None:
        return None
    if isinstance(raw, (list, tuple, set)):
        tokens = [str(item) for item in raw]
    else:
        text = str(raw).strip()
        if not text:
            return None
        tokens = re.split(r"[,，、;\s]+", text)

    pages: set[int] = set()
    for token in tokens:
        token = token.strip()
        if not token:
            continue
        match = re.fullmatch(r"(\d+)\s*[-~]\s*(\d+)", token)
        try:
            if match:
                start, end = int(match.group(1)), int(match.group(2))
                if start > end:
                    start, end = end, start
                pages.update(range(start, end + 1))
            elif re.fullmatch(r"\d+", token):
                pages.add(int(token))
            else:
                raise ValueError(token)
        except ValueError as exc:
            raise OcrError(
                f"页码格式不正确：{token!r}，示例：3,7-9。",
                "invalid_pages",
            ) from exc

    if not pages:
        return None
    if min(pages) < 1 or max(pages) > page_count:
        raise OcrError(
            f"页码超出范围：文档共 {page_count} 页，当前选择 "
            f"{min(pages)}-{max(pages)} 页。",
            "invalid_pages",
        )
    return sorted(pages)


def _normalize_for_compare(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"\s+", "", normalized)


def _clean_ocr_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = text.strip()
    fenced = re.fullmatch(r"```(?:markdown|md)?\s*\n(.*?)\n```", text, re.S | re.I)
    if fenced:
        text = fenced.group(1).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) > MAX_OCR_CHARS:
        text = text[:MAX_OCR_CHARS].rstrip()
    return text


def _friendly_ocr_error(exc: BaseException, model: str) -> OcrError:
    message = str(exc)
    lowered = message.lower()
    if "not found" in lowered or "pull" in lowered:
        return OcrError(
            f"OCR 模型 {model!r} 不可用，请先执行：ollama pull {model}",
            "ocr_model_missing",
        )
    if "connection" in lowered or "refused" in lowered:
        return OcrError(
            f"无法连接 Ollama 服务（{HOST}），请确认 ollama serve 正在运行。",
            "ocr_unavailable",
        )
    return OcrError(f"OCR 模型 {model!r} 调用失败：{message}", "ocr_failed")


def _render_page_with_pymupdf(
    source: bytes | str | Path, page_number: int, dpi: int
) -> bytes:
    import fitz  # type: ignore[import-not-found]

    if isinstance(source, (str, Path)):
        document = fitz.open(str(source))
    else:
        document = fitz.open(stream=source, filetype="pdf")
    with document:
        page = document[page_number - 1]
        pixmap = page.get_pixmap(dpi=dpi)
        return pixmap.tobytes("png")


def _render_page_with_pdftoppm(
    source: bytes | str | Path, page_number: int, dpi: int
) -> bytes:
    with tempfile.TemporaryDirectory(prefix="robodocs-ocr-") as directory:
        workdir = Path(directory)
        if isinstance(source, (str, Path)):
            pdf_path = Path(source)
        else:
            pdf_path = workdir / "source.pdf"
            pdf_path.write_bytes(source)
        prefix = workdir / "page"
        command = [
            "pdftoppm",
            "-png",
            "-r",
            str(dpi),
            "-f",
            str(page_number),
            "-l",
            str(page_number),
            "-singlefile",
            str(pdf_path),
            str(prefix),
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise OcrError(
                f"PDF 页面渲染失败：{exc}", "ocr_render_failed"
            ) from exc
        image_path = prefix.with_suffix(".png")
        if completed.returncode != 0 or not image_path.is_file():
            detail = completed.stderr.decode("utf-8", "replace").strip()
            raise OcrError(
                f"PDF 页面渲染失败：{detail or 'pdftoppm 未生成图片'}",
                "ocr_render_failed",
            )
        return image_path.read_bytes()


def render_page(
    source: bytes | str | Path,
    page_number: int,
    dpi: Optional[int] = None,
) -> bytes:
    """把 PDF 指定页渲染成 PNG 字节；可传路径避免整份 PDF 进内存。"""
    renderer, hint = _renderer()
    if not renderer:
        raise OcrError(hint, "ocr_renderer_missing")
    resolution = int(dpi or DPI)
    if renderer == "pymupdf":
        try:
            return _render_page_with_pymupdf(source, page_number, resolution)
        except OcrError:
            raise
        except Exception as exc:
            raise OcrError(
                f"PDF 第 {page_number} 页渲染失败：{exc}", "ocr_render_failed"
            ) from exc
    try:
        return _render_page_with_pdftoppm(source, page_number, resolution)
    except OcrError:
        raise
    except Exception as exc:
        raise OcrError(
            f"PDF 第 {page_number} 页渲染失败：{exc}", "ocr_render_failed"
        ) from exc


def ocr_image(image: bytes, model: str) -> str:
    """调用 Ollama 视觉模型识别一页图片，返回 Markdown 文本。"""
    if not image:
        raise OcrError("页面图片为空。", "ocr_render_failed")
    try:
        with inference_slot():
            client = Client(host=HOST, timeout=TIMEOUT_SECONDS)
            response = client.chat(
                model=model,
                messages=[
                    {
                        "role": "user",
                        "content": OCR_PROMPT,
                        "images": [image],
                    }
                ],
                options={"temperature": 0},
                keep_alive=KEEP_ALIVE,
            )
    except OcrError:
        raise
    except Exception as exc:
        raise _friendly_ocr_error(exc, model) from exc

    message = (
        response.get("message")
        if isinstance(response, Mapping)
        else getattr(response, "message", None)
    )
    content = (
        message.get("content")
        if isinstance(message, Mapping)
        else getattr(message, "content", None)
    )
    text = _clean_ocr_text(str(content or ""))
    if not text:
        raise OcrError(
            f"OCR 模型 {model!r} 没有返回文本。", "ocr_empty_result"
        )
    return text


def _ocr_page(
    source: bytes | str | Path, page_number: int, model: str
) -> Dict[str, Any]:
    started = time.perf_counter()
    try:
        image = render_page(source, page_number)
        text = ocr_image(image, model)
        return {
            "page_number": page_number,
            "model": model,
            "text": text,
            "status": "succeeded",
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
            "error": "",
        }
    except OcrError as exc:
        return {
            "page_number": page_number,
            "model": model,
            "text": "",
            "status": "failed",
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
            "error": str(exc),
            "code": exc.code,
        }


def _text_record(page_number: int, text: str) -> Dict[str, Any]:
    cleaned = (text or "").strip()
    return {
        "page_number": page_number,
        "method": "text",
        "model": "",
        "engine": "text",
        "text": cleaned,
        "status": "succeeded" if cleaned else "empty",
        "elapsed_ms": 0,
        "error": "",
        "alternatives": [],
    }


def _ocr_record(page_number: int, result: Mapping[str, Any], method: str) -> Dict[str, Any]:
    return {
        "page_number": page_number,
        "method": method,
        "model": result.get("model", ""),
        "engine": result.get("model", ""),
        "text": result.get("text", ""),
        "status": "succeeded" if result.get("status") == "succeeded" else "failed",
        "elapsed_ms": result.get("elapsed_ms", 0),
        "error": result.get("error", ""),
        "code": result.get("code", ""),
        "alternatives": [],
    }


def process_pdf(
    source: bytes | str | Path,
    page_texts: Sequence[str],
    *,
    mode: Optional[str] = None,
    pages: Any = None,
    existing: Optional[Mapping[int, Mapping[str, Any]]] = None,
    on_page: Optional[Callable[[Mapping[str, Any]], None]] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
) -> List[Dict[str, Any]]:
    """按模式处理每一页，返回逐页记录。

    mode:
      - off:     只使用文字层（导入预览使用）；
      - auto:    有足够文字的页面直接提取，扫描页调用主 OCR；
      - ocr:     指定页或全部页面调用主 OCR；
      - compare: 指定页或全部页面依次调用两个 OCR 引擎。
    """
    selected_mode = str(mode or DEFAULT_MODE).strip().lower()
    if selected_mode not in DEFAULT_MODES:
        raise OcrError(
            f"未知 OCR 模式：{selected_mode}。可选值："
            + "、".join(DEFAULT_MODES),
            "invalid_ocr_mode",
        )

    page_count = len(page_texts)
    if page_count == 0:
        return []

    requested_pages = parse_page_selection(pages, page_count)
    explicit_pages = requested_pages is not None
    selected = set(requested_pages or range(1, page_count + 1))

    if selected_mode == "auto":
        ocr_pages = {
            number
            for number in selected
            if len((page_texts[number - 1] or "").strip()) < MIN_PAGE_CHARS
        }
    elif selected_mode == "ocr":
        ocr_pages = set(selected) if explicit_pages else set(range(1, page_count + 1))
    elif selected_mode == "compare":
        ocr_pages = set(selected) if explicit_pages else set(range(1, page_count + 1))
    else:
        ocr_pages = set()

    compare_pages = ocr_pages if selected_mode == "compare" else set()

    if ocr_pages and not ENABLED:
        if selected_mode == "auto":
            # 自动模式在 OCR 关闭时退化为纯文本提取，扫描页留给导入后的提示。
            ocr_pages = set()
        else:
            raise OcrError(
                "OCR 已在配置中禁用，请检查 [ocr] enabled 配置。",
                "ocr_disabled",
            )

    if len(ocr_pages) > MAX_PAGES:
        raise OcrError(
            f"本次需要 OCR {len(ocr_pages)} 页，超过 [ocr] max_pages="
            f"{MAX_PAGES}。请缩小页码范围后重试。",
            "too_many_ocr_pages",
        )
    if len(compare_pages) > MAX_COMPARE_PAGES:
        raise OcrError(
            f"双 OCR 对比最多 {MAX_COMPARE_PAGES} 页，当前选择 "
            f"{len(compare_pages)} 页。请缩小页码范围。",
            "too_many_compare_pages",
        )

    def emit(record: Dict[str, Any], page_number: int) -> None:
        records.append(record)
        if on_page is not None:
            on_page(record)
        if on_progress is not None:
            on_progress(
                page_number,
                page_count,
                "ocr" if page_number in ocr_pages else "processing",
            )

    records: List[Dict[str, Any]] = []
    for page_number in range(1, page_count + 1):
        previous = existing.get(page_number) if existing else None
        if previous is not None:
            records.append(dict(previous))
            continue

        text = page_texts[page_number - 1] or ""
        if page_number not in ocr_pages:
            emit(_text_record(page_number, text), page_number)
            continue

        if page_number in compare_pages:
            primary = _ocr_page(source, page_number, PRIMARY_MODEL)
            secondary = _ocr_page(source, page_number, SECONDARY_MODEL)
            primary_record = _ocr_record(page_number, primary, "compare")
            secondary_record = _ocr_record(page_number, secondary, "compare")
            primary_record["alternatives"] = [secondary_record]
            primary_record["comparison"] = {
                "primary_model": PRIMARY_MODEL,
                "secondary_model": SECONDARY_MODEL,
                "identical": (
                    _normalize_for_compare(primary.get("text", ""))
                    == _normalize_for_compare(secondary.get("text", ""))
                    if primary.get("status") == "succeeded"
                    and secondary.get("status") == "succeeded"
                    else None
                ),
                "note": "输出不一致只表示需要人工核对，不代表任一引擎错误。",
            }

            if primary.get("status") == "succeeded":
                emit(primary_record, page_number)
                continue

            # 主引擎失败时，用次引擎结果兜底，但保留失败信息。
            fallback_text = secondary.get("text", "") or text
            if fallback_text:
                primary_record.update(
                    {
                        "text": fallback_text,
                        "status": "partial",
                        "error": primary.get("error", ""),
                    }
                )
            emit(primary_record, page_number)
            continue

        result = _ocr_page(source, page_number, PRIMARY_MODEL)
        record = _ocr_record(page_number, result, "ocr")
        if result.get("status") != "succeeded" and text.strip():
            record.update(
                {
                    "method": "text",
                    "model": "",
                    "engine": "text",
                    "text": text.strip(),
                    "status": "partial",
                }
            )
        emit(record, page_number)

    return records


def page_markdown(record: Mapping[str, Any]) -> str:
    """把逐页记录拼成带页码标记的 Markdown 片段。"""
    text = str(record.get("text") or "").strip()
    marker = f"<!-- 第 {int(record['page_number'])} 页 -->"
    return f"{marker}\n\n{text}".strip()


def iter_page_markdown(records: Iterable[Mapping[str, Any]]) -> Iterable[str]:
    for record in records:
        yield page_markdown(record)
