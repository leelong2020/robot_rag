#!/usr/bin/env python3
"""把示例知识库复制到指定目录，便于第一次运行或本地演示。"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEMO_DIR = PROJECT_ROOT / "examples" / "demo-kb"
DEFAULT_TARGET = PROJECT_ROOT / "rag_data" / "demo-kb"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="复制示例知识库")
    parser.add_argument(
        "--target",
        type=Path,
        default=DEFAULT_TARGET,
        help=f"目标目录，默认 {DEFAULT_TARGET}",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="目标目录已有文件时仍然覆盖同名文件",
    )
    args = parser.parse_args(argv)

    target = args.target.expanduser()
    if not DEMO_DIR.is_dir():
        print(f"示例知识库不存在：{DEMO_DIR}", file=sys.stderr)
        return 1

    if target.exists() and any(target.iterdir()) and not args.force:
        print(
            f"目标目录已有内容：{target}\n"
            "为避免覆盖，本次未复制。确认要覆盖同名文件时加 --force。",
            file=sys.stderr,
        )
        return 1

    target.mkdir(parents=True, exist_ok=True)
    shutil.copytree(DEMO_DIR, target, dirs_exist_ok=True)
    print(f"示例知识库已复制到：{target}")
    print("下一步：")
    print(f"  KB_DIR={target} uv run python src/rag.py index")
    print(f"  KB_DIR={target} uv run python src/rag.py web")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
