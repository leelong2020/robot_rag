#!/usr/bin/env python3
"""兼容入口：``python web.py`` 等价于启动 FastAPI 后端。"""

from src.web import main


if __name__ == "__main__":
    raise SystemExit(main())
