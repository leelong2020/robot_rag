#!/usr/bin/env python3
"""按 Ollama 实际已安装模型校准部署配置。

首次部署时 config.toml 可能来自示例文件，模型名与目标机器的
``ollama list`` 不一致。这个脚本只修正配置文件中当前不存在的模型名，
不覆盖已经可用的自定义配置。Ollama 不可达时只打印警告，不影响服务启动。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# 只处理影响核心流程的模型；优先选择项目默认使用的名称。
PREFERRED: Dict[Tuple[str, str], List[str]] = {
    ("ollama", "embed_model"): [
        "embeddinggemma-2:latest",
        "embeddinggemma:latest",
        "embeddinggemma",
    ],
    ("ollama", "chat_model"): [
        "gemma4:12b",
        "gemma4:e2b",
        "qwen3.5:9b",
    ],
}

FIELD_RE = re.compile(
    r'^(\s*)([A-Za-z0-9_]+)(\s*=\s*)"([^"]*)"(.*)$'
)


def load_config(path: Path) -> Dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SystemExit(f"无法读取配置文件 {path}：{exc}") from exc


def fetch_models(host: str) -> Optional[List[str]]:
    url = host.rstrip("/") + "/api/tags"
    request = urllib.request.Request(
        url, headers={"Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.load(response)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        print(
            f"警告：无法读取 Ollama 模型列表（{host}）：{exc}",
            file=sys.stderr,
        )
        return None

    models: List[str] = []
    for item in payload.get("models", []):
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("model")
        if isinstance(name, str) and name.strip():
            models.append(name.strip())
    return models


def choose_model(
    installed: List[str],
    current: str,
    preferred: List[str],
    *,
    fallback_hint: str = "",
) -> str:
    if current and current in installed:
        return current
    for candidate in preferred:
        if candidate in installed:
            return candidate
    if fallback_hint:
        for name in installed:
            if fallback_hint in name.lower():
                return name
    return current


def choose_chat_model(installed: List[str], current: str) -> str:
    selected = choose_model(
        installed, current, PREFERRED[("ollama", "chat_model")]
    )
    if selected and selected in installed:
        return selected
    excluded = ("embed", "ocr", "lighton", "tev")
    for name in installed:
        lowered = name.lower()
        if not any(token in lowered for token in excluded):
            return name
    return current


def update_config(path: Path, updates: Dict[Tuple[str, str], str]) -> None:
    text = path.read_text(encoding="utf-8")
    section = ""
    changed: List[Tuple[str, str, str, str]] = []
    lines: List[str] = []

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()

        match = FIELD_RE.match(line)
        if match:
            key = match.group(2)
            current = match.group(4)
            target = updates.get((section, key))
            if target and target != current:
                line = (
                    f'{match.group(1)}{key}{match.group(3)}'
                    f'"{target}"{match.group(5)}'
                )
                changed.append((section, key, current, target))
        lines.append(line)

    if not changed:
        print("模型配置与 Ollama 已安装模型一致。")
        return

    mode = path.stat().st_mode & 0o777
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temporary.chmod(mode)
    temporary.replace(path)

    for section, key, current, target in changed:
        print(f"{section}.{key}: {current or '空'} -> {target}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="按 Ollama 已安装模型校准 RoboDocs Lab 配置"
    )
    parser.add_argument("config", type=Path, help="config.toml 路径")
    parser.add_argument(
        "--host",
        default="",
        help="Ollama 地址，默认读取 [ollama] host",
    )
    args = parser.parse_args(argv)

    if not args.config.is_file():
        raise SystemExit(f"配置文件不存在：{args.config}")

    config = load_config(args.config)
    ollama = config.get("ollama") or {}
    host = str(args.host or ollama.get("host") or "http://127.0.0.1:11434")
    installed = fetch_models(host)
    if installed is None:
        return 0
    if not installed:
        print("警告：Ollama 没有已安装模型，跳过模型配置校准。", file=sys.stderr)
        return 0

    updates: Dict[Tuple[str, str], str] = {}
    embed_current = str(ollama.get("embed_model") or "")
    embed_target = choose_model(
        installed,
        embed_current,
        PREFERRED[("ollama", "embed_model")],
        fallback_hint="embed",
    )
    if embed_target:
        updates[("ollama", "embed_model")] = embed_target

    chat_current = str(ollama.get("chat_model") or "")
    chat_target = choose_chat_model(installed, chat_current)
    if chat_target:
        updates[("ollama", "chat_model")] = chat_target

    update_config(args.config, updates)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
