#!/usr/bin/env bash
# RoboDocs Lab 一键启动脚本。
#
# 用法：
#   ./run.sh dev                  前后端开发模式（默认）
#   ./run.sh web                  构建前端并启动单端口服务
#   ./run.sh backend              只启动 FastAPI 后端
#   ./run.sh mcp                  启动 MCP 服务（默认 127.0.0.1:61122）
#   ./run.sh frontend             只启动 Vite 前端开发服务器
#   ./run.sh build                构建前端到 frontend/dist
#   ./run.sh index                重建知识库索引
#
# 常用环境变量：
#   HOST / PORT                   监听地址与端口（默认读取 config.toml 的 [web]）
#   OPEN=1                        启动后自动打开浏览器
#   VITE_DEV_PORT=5200            前端开发服务器端口
#   RAG_CONFIG=/path/rag.toml     指定配置文件
#
# 额外参数会透传给最后的命令，例如：./run.sh index --config /tmp/rag.toml

set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

COMMAND="dev"
OPEN="${OPEN:-0}"
EXTRA_ARGS=()

usage() {
  cat <<'EOF'
RoboDocs Lab 一键启动脚本。

用法：./run.sh [命令] [选项]

命令：
  dev        前后端开发模式（默认）
  web        构建前端并启动单端口服务
  backend    只启动 FastAPI 后端
  mcp        启动 MCP 服务（默认端口 61122）
  frontend   只启动 Vite 前端开发服务器
  build      构建前端到 frontend/dist
  index      重建知识库索引

选项：
  --host H   后端监听地址（默认读取 config.toml 的 [web] host）
  --port P   后端监听端口（默认读取 config.toml 的 [web] port）
  --open     启动后自动打开浏览器
  -h, --help 显示帮助

环境变量：
  HOST / PORT               等价于 --host / --port
  VITE_DEV_PORT=5200        前端开发服务器端口
  RAG_CONFIG=/path/rag.toml 指定配置文件
  MCP_TOKEN=...             MCP 调用 Token（也可写在 config.toml 的 [mcp]）
  MCP_PORT=61122            MCP 服务端口
  OPEN=1                    等价于 --open

示例：
  ./run.sh                        # 前后端一起启动
  PORT=8001 ./run.sh dev
  ./run.sh web --port 8080
  ./run.sh mcp
  ./run.sh index --config /tmp/rag.toml
EOF
}

# 解析命令与参数；--host/--port 与位置参数都可选。
while (($#)); do
  case "$1" in
    dev|web|backend|mcp|frontend|build|index)
      COMMAND="$1"
      shift
      ;;
    --open)
      OPEN=1
      shift
      ;;
    --host)
      [[ $# -ge 2 ]] || { echo "--host 缺少参数" >&2; exit 2; }
      HOST="$2"
      shift 2
      ;;
    --port)
      [[ $# -ge 2 ]] || { echo "--port 缺少参数" >&2; exit 2; }
      PORT="$2"
      shift 2
      ;;
    -h|--help|help)
      usage
      exit 0
      ;;
    --)
      shift
      EXTRA_ARGS+=("$@")
      break
      ;;
    *)
      EXTRA_ARGS+=("$1")
      shift
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Python 运行环境：优先 uv，其次项目内 .venv，最后系统 python3。
# ---------------------------------------------------------------------------
if command -v uv >/dev/null 2>&1; then
  PY=(uv run python)
elif [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
  PY=("$ROOT_DIR/.venv/bin/python")
elif command -v python3 >/dev/null 2>&1; then
  PY=(python3)
else
  echo "未找到 Python 运行环境：请安装 uv，或创建 .venv。" >&2
  exit 1
fi

ensure_python_deps() {
  if ! "${PY[@]}" -c 'import fastapi, uvicorn, mcp' >/dev/null 2>&1; then
    echo "缺少 Python 依赖，正在安装（uv sync）…"
    if command -v uv >/dev/null 2>&1; then
      uv sync
    else
      echo "请先执行：uv sync  或  pip install -e ." >&2
      exit 1
    fi
  fi
}

# 从 config.toml 读取 [web] host / port，失败时回退 127.0.0.1:8000。
config_web() {
  "${PY[@]}" - "${RAG_CONFIG:-$ROOT_DIR/config.toml}" <<'PY' 2>/dev/null || printf '127.0.0.1\n8000\n'
import sys, tomllib

web = {}
try:
    with open(sys.argv[1], "rb") as handle:
        web = tomllib.load(handle).get("web", {})
except Exception:
    pass
print(web.get("host", "127.0.0.1"))
print(web.get("port", 8000))
PY
}

readarray -t WEB_CFG < <(config_web)
HOST="${HOST:-${WEB_CFG[0]:-127.0.0.1}}"
PORT="${PORT:-${WEB_CFG[1]:-8000}}"

case "$PORT" in
  ''|*[!0-9]*)
    echo "端口不合法：$PORT" >&2
    exit 2
    ;;
esac

# ---------------------------------------------------------------------------
# 前端包管理器与依赖。
# ---------------------------------------------------------------------------
detect_pm() {
  if [[ -f frontend/pnpm-lock.yaml ]] && command -v pnpm >/dev/null 2>&1; then
    PM=(pnpm)
  elif [[ -f frontend/package-lock.json ]] && command -v npm >/dev/null 2>&1; then
    PM=(npm)
  elif [[ -f frontend/yarn.lock ]] && command -v yarn >/dev/null 2>&1; then
    PM=(yarn)
  elif command -v pnpm >/dev/null 2>&1; then
    PM=(pnpm)
  elif command -v npm >/dev/null 2>&1; then
    PM=(npm)
  else
    echo "未找到前端包管理器，请安装 pnpm 或 npm。" >&2
    exit 1
  fi
}

ensure_frontend_deps() {
  detect_pm
  if [[ ! -d frontend/node_modules ]]; then
    echo "安装前端依赖（${PM[*]} install）…"
    (cd frontend && "${PM[@]}" install)
  fi
}

build_frontend() {
  ensure_frontend_deps
  echo "构建前端（frontend/dist）…"
  (cd frontend && "${PM[@]}" run build)
}

# 前端产物缺失，或源码/配置比产物新时，需要重新构建。
needs_build() {
  [[ -f frontend/dist/index.html ]] || return 0
  local newer
  newer="$(find \
    frontend/src frontend/index.html frontend/vite.config.js \
    frontend/package.json frontend/package-lock.json \
    -newer frontend/dist/index.html -print -quit 2>/dev/null || true)"
  [[ -n "$newer" ]]
}

# ---------------------------------------------------------------------------
# 进程管理与退出清理。
# ---------------------------------------------------------------------------
PIDS=()

cleanup() {
  trap - INT TERM EXIT
  for pid in ${PIDS[@]+"${PIDS[@]}"}; do
    pkill -TERM -P "$pid" 2>/dev/null || true
    kill -TERM "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}

trap cleanup INT TERM EXIT

start_backend() {
  ensure_python_deps
  local args=("${PY[@]}" src/rag.py web --host "$HOST" --port "$PORT")
  [[ "$OPEN" == "1" ]] && args+=(--open)
  ((${#EXTRA_ARGS[@]})) && args+=("${EXTRA_ARGS[@]}")
  "${args[@]}" &
  BACKEND_PID=$!
  PIDS+=("$BACKEND_PID")
}

start_frontend() {
  ensure_frontend_deps
  (
    cd frontend
    VITE_BACKEND_URL="http://127.0.0.1:$PORT" \
      "${PM[@]}" run dev
  ) &
  FRONTEND_PID=$!
  PIDS+=("$FRONTEND_PID")
}

wait_for_backend() {
  local url="http://127.0.0.1:$PORT/health"
  if command -v curl >/dev/null 2>&1; then
    for _ in $(seq 1 60); do
      if curl -fsS --max-time 1 "$url" >/dev/null 2>&1; then
        return 0
      fi
      kill -0 "$BACKEND_PID" 2>/dev/null || return 1
      sleep 0.5
    done
    return 1
  fi
  sleep 2
}

banner() {
  if [[ "$COMMAND" == "dev" ]]; then
    echo
    echo "前端开发服务器：http://127.0.0.1:${VITE_DEV_PORT:-5173}/"
    echo "  /api 代理到后端 http://127.0.0.1:$PORT"
    echo
  fi
}

# ---------------------------------------------------------------------------
# 主流程。
# ---------------------------------------------------------------------------
case "$COMMAND" in
  web)
    if needs_build; then
      build_frontend
    fi
    start_backend
    wait "$BACKEND_PID"
    ;;

  backend)
    start_backend
    wait "$BACKEND_PID"
    ;;

  mcp)
    ensure_python_deps
    args=("${PY[@]}" -m backend.mcp_service)
    ((${#EXTRA_ARGS[@]})) && args+=("${EXTRA_ARGS[@]}")
    "${args[@]}"
    ;;

  frontend)
    ensure_frontend_deps
    echo "前端开发服务器：http://127.0.0.1:${VITE_DEV_PORT:-5173}/"
    echo "代理后端：http://127.0.0.1:$PORT"
    cd frontend
    VITE_BACKEND_URL="http://127.0.0.1:$PORT" "${PM[@]}" run dev
    ;;

  build)
    build_frontend
    ;;

  index)
    ensure_python_deps
    if ((${#EXTRA_ARGS[@]})); then
      "${PY[@]}" src/rag.py index "${EXTRA_ARGS[@]}"
    else
      "${PY[@]}" src/rag.py index
    fi
    ;;

  dev)
    banner
    start_backend
    if ! wait_for_backend; then
      echo "后端启动失败，请检查上方日志。" >&2
      exit 1
    fi
    start_frontend
    # 任一子进程退出就整体退出，避免留下孤儿服务。
    wait -n "$BACKEND_PID" "$FRONTEND_PID"
    ;;
esac
