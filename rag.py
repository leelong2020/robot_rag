#!/usr/bin/env python3
"""兼容入口：``python rag.py ...`` 等价于 ``python src/rag.py ...``。"""

from src.rag import main


if __name__ == "__main__":
    raise SystemExit(main())
