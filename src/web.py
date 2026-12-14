#!/usr/bin/env python3
"""兼容入口：旧的 ``src.web`` 现在转发到 FastAPI 后端。

新代码请直接使用 ``backend.app.main`` 或 ``uv run python src/rag.py web``。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.main import create_app, run_web  # noqa: E402
from backend.app.main import main as _main  # noqa: E402


def main(argv: Optional[Sequence[str]] = None) -> int:
    return _main(argv)


__all__ = ["create_app", "run_web", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
