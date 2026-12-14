#!/usr/bin/env bash
# RoboDocs Lab 部署脚本：安装到 /opt，配置 systemd 与 nginx。
#
# 用法：
#   sudo ./deploy/install.sh
#   sudo ./deploy/install.sh --server-name docs.example.com --build-index
#
# 默认值：
#   应用目录   /opt/robodocs-lab
#   运行用户   robodocs
#   Web 端口   8010（systemd 内部监听 127.0.0.1）
#   MCP 端口   61122（systemd 内部监听 127.0.0.1）
#   环境文件   /etc/robodocs-lab/mcp.env
#   Nginx 配置 /etc/nginx/conf.d/robodocs-lab.conf

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

APP_NAME="robodocs-lab"
APP_DIR="${APP_DIR:-/opt/robodocs-lab}"
APP_USER="${APP_USER:-robodocs}"
APP_GROUP="${APP_GROUP:-$APP_USER}"
WEB_PORT="${WEB_PORT:-8010}"
MCP_PORT="${MCP_PORT:-61122}"
SERVER_NAME="${SERVER_NAME:-_}"
ENV_DIR="${ENV_DIR:-/etc/robodocs-lab}"
ENV_FILE="$ENV_DIR/mcp.env"
NGINX_CONF="${NGINX_CONF:-/etc/nginx/conf.d/robodocs-lab.conf}"
NGINX_SNIPPET="${NGINX_SNIPPET:-/etc/nginx/snippets/robodocs-lab-locations.conf}"
SSL_CERT="${SSL_CERT:-}"
SSL_KEY="${SSL_KEY:-}"
SKIP_FRONTEND=0
BUILD_INDEX=0
WITH_NGINX=1
INSTALL_UV=0
UV_BIN="${UV_BIN:-}"
PYTHON_BIN="${PYTHON_BIN:-}"
CN_MIRROR=0
PYPI_INDEX="${PYPI_INDEX:-https://pypi.tuna.tsinghua.edu.cn/simple}"
PYTHON_INSTALL_MIRROR="${PYTHON_INSTALL_MIRROR:-https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone/}"
NODE_BIN_DIR="${NODE_BIN_DIR:-}"
PNPM_BIN="${PNPM_BIN:-}"
NPM_BIN="${NPM_BIN:-}"
SUDO_HOME=""

usage() {
  cat <<'EOF'
RoboDocs Lab 部署脚本

用法：sudo ./deploy/install.sh [选项]

选项：
  --app-dir DIR        安装目录，默认 /opt/robodocs-lab
  --user USER          systemd 运行用户，默认 robodocs
  --web-port PORT      Web 内部端口，默认 8010
  --mcp-port PORT      MCP 内部端口，默认 61122
  --server-name NAME   Nginx server_name，默认自动检测本机全部 IPv4
                       多个名称用空格分隔，例如 "docs.example.com 203.0.113.20"
  --skip-frontend      跳过前端构建（要求已有 frontend/dist）
  --build-index        部署完成后重建知识库索引（需要 Ollama）
  --no-nginx           只安装 systemd 服务，不写 Nginx 配置
  --install-uv         找不到 uv 时自动安装到 /root/.local/bin
  --cn-mirror          使用国内 PyPI 和 Python 下载镜像
  --ssl-cert PATH      SSL 证书链文件（fullchain.pem）
  --ssl-key PATH       SSL 私钥文件（privkey.pem）
  -h, --help           显示帮助

环境变量：
  APP_DIR / APP_USER / APP_GROUP / WEB_PORT / MCP_PORT
  SERVER_NAME / ENV_DIR / NGINX_CONF / UV_BIN / NODE_BIN_DIR
  PNPM_BIN / NPM_BIN / PYTHON_BIN
  PYPI_INDEX / PYTHON_INSTALL_MIRROR
  SSL_CERT / SSL_KEY / NGINX_SNIPPET

注意：
  - 脚本必须以 root 或 sudo 运行；
  - MCP 服务的外部入口是 http://<域名>/mcp，Token 保存在 ENV_FILE；
  - Web 和 MCP 只监听 127.0.0.1，外部访问统一经过 Nginx。

示例：
  sudo ./deploy/install.sh
  sudo ./deploy/install.sh --server-name docs.example.com
  sudo ./deploy/install.sh --app-dir /opt/robodocs-lab --build-index
  sudo ./deploy/install.sh --cn-mirror
  sudo ./deploy/install.sh \
    --server-name docs.example.com \
    --ssl-cert /etc/letsencrypt/live/docs.example.com/fullchain.pem \
    --ssl-key /etc/letsencrypt/live/docs.example.com/privkey.pem
EOF
}

log() {
  printf '\n[%s] %s\n' "$(date '+%H:%M:%S')" "$*"
}

die() {
  printf '错误：%s\n' "$*" >&2
  exit 1
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "缺少命令 $1，请先安装。"
}

resolve_uv() {
  if [[ -n "$UV_BIN" ]]; then
    [[ -x "$UV_BIN" ]] || die "UV_BIN 指向的文件不可执行：$UV_BIN"
    return 0
  fi

  local candidate=""
  local sudo_home=""
  local -a candidates=()

  candidate="$(command -v uv 2>/dev/null || true)"
  [[ -n "$candidate" ]] && candidates+=("$candidate")
  candidates+=(/usr/local/bin/uv /usr/bin/uv /root/.local/bin/uv)

  # sudo 会重置 PATH；尝试从发起 sudo 的普通用户目录中找 uv。
  if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
    sudo_home="$(getent passwd "$SUDO_USER" | cut -d: -f6 || true)"
    if [[ -n "$sudo_home" ]]; then
      candidates+=(
        "$sudo_home/.local/bin/uv"
        "$sudo_home/.cargo/bin/uv"
      )
    fi
  fi

  for candidate in "${candidates[@]}"; do
    if [[ -x "$candidate" ]]; then
      UV_BIN="$candidate"
      return 0
    fi
  done
  return 1
}

resolve_python() {
  local candidate=""
  local -a candidates=()

  if [[ -n "$PYTHON_BIN" ]]; then
    [[ -x "$PYTHON_BIN" ]] \
      || die "PYTHON_BIN 不可执行：$PYTHON_BIN"
    "$PYTHON_BIN" -c \
      'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' \
      2>/dev/null \
      || die "PYTHON_BIN 需要 Python >= 3.11：$PYTHON_BIN"
    return 0
  fi

  candidate="$(command -v python3 2>/dev/null || true)"
  candidates+=(/usr/bin/python3 /usr/local/bin/python3)
  [[ -n "$candidate" ]] && candidates+=("$candidate")

  for candidate in "${candidates[@]}"; do
    if [[ -x "$candidate" ]] \
      && "$candidate" -c \
        'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' \
        2>/dev/null; then
      PYTHON_BIN="$candidate"
      return 0
    fi
  done
  return 1
}

resolve_node_toolchain() {
  local dir=""
  local candidate=""
  local node_path=""
  local -a dirs=()

  if [[ -n "$NODE_BIN_DIR" ]]; then
    [[ -x "$NODE_BIN_DIR/node" ]] \
      || die "NODE_BIN_DIR 中没有可执行的 node：$NODE_BIN_DIR"
    export PATH="$NODE_BIN_DIR:$PATH"
  else
    node_path="$(command -v node 2>/dev/null || true)"
    [[ -n "$node_path" ]] && dirs+=("$(dirname "$node_path")")

    # sudo 会重置 PATH；优先使用发起 sudo 用户的 nvm/volta 环境。
    if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
      SUDO_HOME="$(getent passwd "$SUDO_USER" | cut -d: -f6 || true)"
      if [[ -n "$SUDO_HOME" ]]; then
        while IFS= read -r dir; do
          dirs+=("$dir")
        done < <(
          for d in "$SUDO_HOME"/.nvm/versions/node/*/bin; do
            [[ -d "$d" ]] && printf '%s\n' "$d"
          done | sort -Vr
        )
        dirs+=("$SUDO_HOME/.volta/bin" "$SUDO_HOME/.local/bin")
      fi
    fi

    while IFS= read -r dir; do
      dirs+=("$dir")
    done < <(
      for d in /root/.nvm/versions/node/*/bin; do
        [[ -d "$d" ]] && printf '%s\n' "$d"
      done | sort -Vr
    )
    dirs+=(/usr/local/bin /usr/bin)

    for dir in "${dirs[@]}"; do
      if [[ -x "$dir/node" ]]; then
        NODE_BIN_DIR="$dir"
        break
      fi
    done
    [[ -n "$NODE_BIN_DIR" ]] || return 1
    export PATH="$NODE_BIN_DIR:$PATH"
  fi

  [[ -n "$PNPM_BIN" ]] || PNPM_BIN="$(command -v pnpm 2>/dev/null || true)"
  [[ -n "$NPM_BIN" ]] || NPM_BIN="$(command -v npm 2>/dev/null || true)"

  if [[ -z "$PNPM_BIN" && -n "$SUDO_HOME" ]]; then
    for candidate in \
      "$SUDO_HOME/.local/share/pnpm/pnpm" \
      "$SUDO_HOME/.local/bin/pnpm"; do
      if [[ -x "$candidate" ]]; then
        PNPM_BIN="$candidate"
        break
      fi
    done
  fi
  if [[ -z "$NPM_BIN" ]]; then
    for candidate in /usr/local/bin/npm /usr/bin/npm; do
      if [[ -x "$candidate" ]]; then
        NPM_BIN="$candidate"
        break
      fi
    done
  fi

  [[ -n "$PNPM_BIN" || -n "$NPM_BIN" ]]
}

while (($#)); do
  case "$1" in
    --app-dir)
      [[ $# -ge 2 ]] || die "--app-dir 缺少参数"
      APP_DIR="$2"
      shift 2
      ;;
    --user)
      [[ $# -ge 2 ]] || die "--user 缺少参数"
      APP_USER="$2"
      APP_GROUP="$2"
      shift 2
      ;;
    --web-port)
      [[ $# -ge 2 ]] || die "--web-port 缺少参数"
      WEB_PORT="$2"
      shift 2
      ;;
    --mcp-port)
      [[ $# -ge 2 ]] || die "--mcp-port 缺少参数"
      MCP_PORT="$2"
      shift 2
      ;;
    --server-name)
      [[ $# -ge 2 ]] || die "--server-name 缺少参数"
      SERVER_NAME="$2"
      shift 2
      ;;
    --skip-frontend)
      SKIP_FRONTEND=1
      shift
      ;;
    --build-index)
      BUILD_INDEX=1
      shift
      ;;
    --no-nginx)
      WITH_NGINX=0
      shift
      ;;
    --install-uv)
      INSTALL_UV=1
      shift
      ;;
    --cn-mirror)
      CN_MIRROR=1
      shift
      ;;
    --ssl-cert)
      [[ $# -ge 2 ]] || die "--ssl-cert 缺少参数"
      SSL_CERT="$2"
      shift 2
      ;;
    --ssl-key)
      [[ $# -ge 2 ]] || die "--ssl-key 缺少参数"
      SSL_KEY="$2"
      shift 2
      ;;
    -h|--help|help)
      usage
      exit 0
      ;;
    *)
      die "未知参数：$1"
      ;;
  esac
done

[[ ${EUID:-$(id -u)} -eq 0 ]] || die "请使用 sudo 或 root 运行此脚本。"
[[ "$APP_DIR" = /* ]] || die "APP_DIR 必须是绝对路径。"
[[ "$APP_DIR" != "/" ]] || die "APP_DIR 不能是根目录。"
[[ "$APP_DIR" != "$SOURCE_DIR" ]] || die "源码目录不能等于 APP_DIR，请先复制项目到 /opt 后再部署。"

for port in "$WEB_PORT" "$MCP_PORT"; do
  [[ "$port" =~ ^[0-9]+$ ]] || die "端口不合法：$port"
  ((port >= 1 && port <= 65535)) || die "端口超出范围：$port"
done
[[ "$WEB_PORT" != "$MCP_PORT" ]] || die "Web 端口和 MCP 端口不能相同。"

if [[ "$APP_USER" == "root" ]]; then
  die "不建议使用 root 运行服务，请指定普通系统用户。"
fi
if [[ ! "$APP_USER" =~ ^[a-zA-Z_][a-zA-Z0-9_.-]*$ ]]; then
  die "用户名不合法：$APP_USER"
fi

if [[ -n "$SSL_CERT" || -n "$SSL_KEY" ]]; then
  [[ -n "$SSL_CERT" && -n "$SSL_KEY" ]] \
    || die "--ssl-cert 和 --ssl-key 必须同时提供。"
  [[ -r "$SSL_CERT" ]] || die "无法读取 SSL 证书：$SSL_CERT"
  [[ -r "$SSL_KEY" ]] || die "无法读取 SSL 私钥：$SSL_KEY"
  if ((!WITH_NGINX)); then
    printf '警告：指定了 SSL 证书，但使用了 --no-nginx，SSL 配置不会生效。\n' >&2
  fi
fi

# Nginx 的 server_name "_" 很容易与系统默认站点冲突（conflicting server name）。
# 默认改为自动使用本机全部非回环 IPv4，任一网卡地址访问都能命中本站点。
if [[ "$SERVER_NAME" == "_" ]]; then
  detected_ips="$(
    {
      hostname -I 2>/dev/null || true
    } \
      | tr ' ' '\n' \
      | grep -E '^[0-9]+(\.[0-9]+){3}$' \
      | grep -v '^127\.' \
      | awk '!seen[$0]++' \
      | paste -sd' ' - \
      || true
  )"
  if [[ -n "$detected_ips" ]]; then
    SERVER_NAME="$detected_ips"
  else
    SERVER_NAME="localhost"
  fi
fi

need_cmd rsync
need_cmd systemctl
need_cmd python3
need_cmd curl

if ! resolve_uv; then
  if ((INSTALL_UV)); then
    log "未找到 uv，使用官方安装脚本安装到 /root/.local/bin"
    curl -LsSf https://astral.sh/uv/install.sh \
      | env INSTALLER_NO_MODIFY_PATH=1 sh
    if ! resolve_uv; then
      die "uv 安装后仍未找到，请设置 UV_BIN=/path/to/uv 后重试。"
    fi
  else
    cat >&2 <<'EOF'
错误：当前 root 环境找不到 uv。

可以选择以下任一方式：

1. 复用当前普通用户已安装的 uv（sudo 会自动尝试其 ~/.local/bin/uv）：
     sudo env PATH="$PATH" ./deploy/install.sh

2. 把已有 uv 复制到系统路径：
     sudo install -m 0755 "$(command -v uv)" /usr/local/bin/uv

3. 使用官方脚本安装到 root：
     curl -LsSf https://astral.sh/uv/install.sh \
       | sudo env INSTALLER_NO_MODIFY_PATH=1 sh
   然后：
     sudo /root/.local/bin/uv --version
     sudo ./deploy/install.sh

4. 让部署脚本自动安装：
     sudo ./deploy/install.sh --install-uv

也可以用 UV_BIN 指定已有 uv 的绝对路径：
     sudo UV_BIN=/path/to/uv ./deploy/install.sh
EOF
    exit 1
  fi
fi
log "使用 uv：$UV_BIN"

if resolve_python; then
  log "使用系统 Python：$PYTHON_BIN"
else
  log "未找到 Python >= 3.11，将使用 uv 托管 Python"
fi

if ((WITH_NGINX)); then
  need_cmd nginx
fi

if ((!SKIP_FRONTEND)); then
  if ! resolve_node_toolchain; then
    cat >&2 <<'EOF'
错误：当前 root 环境找不到 Node.js 工具链（node/npm/pnpm）。

脚本会自动尝试：
  - sudo 发起用户的 ~/.nvm/versions/node/*/bin
  - /root/.nvm/versions/node/*/bin
  - /usr/local/bin、/usr/bin、~/.volta/bin、~/.local/bin

如果普通用户已经用 nvm 安装了 Node，可以直接执行：
  sudo env PATH="$PATH" ./deploy/install.sh

也可以显式指定 Node 目录：
  sudo NODE_BIN_DIR=/home/<用户>/.nvm/versions/node/v24.12.0/bin \
    ./deploy/install.sh

如果 frontend/dist 已经存在，可以跳过前端构建：
  sudo ./deploy/install.sh --skip-frontend
EOF
    exit 1
  fi
  log "使用 Node：$NODE_BIN_DIR"
  log "pnpm：${PNPM_BIN:-未找到（使用 npm）}"
  log "npm：${NPM_BIN:-未找到}"
fi

log "部署目录：$APP_DIR"
log "运行用户：$APP_USER:$APP_GROUP"
log "Nginx server_name：$SERVER_NAME"

# 1. 创建运行用户和应用目录
if ! getent group "$APP_GROUP" >/dev/null 2>&1; then
  groupadd --system "$APP_GROUP"
fi
if ! id "$APP_USER" >/dev/null 2>&1; then
  useradd \
    --system \
    --gid "$APP_GROUP" \
    --home-dir "$APP_DIR" \
    --shell /usr/sbin/nologin \
    "$APP_USER"
fi

install -d -m 0755 "$APP_DIR"
install -d -m 0750 "$ENV_DIR"
install -d -m 0755 /var/cache/robodocs-lab/uv

# 停掉旧服务，避免同步代码时读到半更新状态。
systemctl stop robodocs-web.service 2>/dev/null || true
systemctl stop robodocs-mcp.service 2>/dev/null || true

# 2. 同步代码。数据目录和本地配置不覆盖。
log "同步代码到 $APP_DIR"
rsync -a --delete \
  --exclude='.git/' \
  --exclude='.venv/' \
  --exclude='__pycache__/' \
  --exclude='*.py[cod]' \
  --exclude='.pytest_cache/' \
  --exclude='.ruff_cache/' \
  --exclude='.mypy_cache/' \
  --exclude='frontend/node_modules/' \
  --exclude='frontend/dist/' \
  --exclude='storage/' \
  --exclude='rag_data/' \
  --exclude='config.toml' \
  --exclude='.env' \
  --exclude='.env.*' \
  --exclude='*.pem' \
  --exclude='*.key' \
  "$SOURCE_DIR/" "$APP_DIR/"

# 首次部署时复制本地示例知识库；已有数据不覆盖。
install -d -m 0750 "$APP_DIR/storage" "$APP_DIR/rag_data" "$APP_DIR/.cache"
install -d -m 0755 "$APP_DIR/.python"
if [[ ! -f "$APP_DIR/rag_data/.deployed" ]]; then
  if [[ -z "$(ls -A "$APP_DIR/rag_data" 2>/dev/null)" ]] \
    && [[ -d "$SOURCE_DIR/rag_data" ]] \
    && [[ -n "$(ls -A "$SOURCE_DIR/rag_data" 2>/dev/null)" ]]; then
    rsync -a "$SOURCE_DIR/rag_data/" "$APP_DIR/rag_data/"
  fi
  touch "$APP_DIR/rag_data/.deployed"
fi

# 首次部署时生成生产配置；已有 config.toml 保留用户修改。
if [[ ! -f "$APP_DIR/config.toml" ]]; then
  cp "$APP_DIR/config.example.toml" "$APP_DIR/config.toml"
  chmod 0640 "$APP_DIR/config.toml"
fi

# 按 Ollama 实际安装的模型校准配置，避免首次部署后索引报模型不存在。
log "校准 Ollama 模型配置"
python3 "$SOURCE_DIR/deploy/repair_models.py" "$APP_DIR/config.toml" \
  || printf '警告：模型配置校准失败，请手动检查 [ollama] embed_model / chat_model。\n' >&2

# 3. 安装 Python 依赖
log "安装 Python 依赖（uv sync --frozen --extra ocr）"
UV_ENV=(
  "UV_CACHE_DIR=${UV_CACHE_DIR:-/var/cache/robodocs-lab/uv}"
  "UV_PYTHON_INSTALL_DIR=${UV_PYTHON_INSTALL_DIR:-$APP_DIR/.python}"
)
UV_ARGS=(sync --frozen --extra ocr)
if [[ -n "$PYTHON_BIN" ]]; then
  UV_ARGS+=(--python "$PYTHON_BIN" --no-python-downloads)
fi
if ((CN_MIRROR)); then
  UV_ENV+=(
    "UV_DEFAULT_INDEX=$PYPI_INDEX"
    "UV_PYTHON_INSTALL_MIRROR=$PYTHON_INSTALL_MIRROR"
    "UV_HTTP_TIMEOUT=120"
  )
  log "Python 依赖使用国内镜像：$PYPI_INDEX"
fi
(
  cd "$APP_DIR"
  env "${UV_ENV[@]}" "$UV_BIN" "${UV_ARGS[@]}"
)

# 4. 构建前端
if ((SKIP_FRONTEND)); then
  if [[ -f "$SOURCE_DIR/frontend/dist/index.html" ]]; then
    rsync -a "$SOURCE_DIR/frontend/dist/" "$APP_DIR/frontend/dist/"
  fi
  if [[ ! -f "$APP_DIR/frontend/dist/index.html" ]]; then
    printf '警告：跳过了前端构建，但 %s/frontend/dist/index.html 不存在，页面会返回 503。\n' "$APP_DIR" >&2
  fi
else
  log "构建前端"
  (
    cd "$APP_DIR/frontend"
    export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
    export COREPACK_HOME="${COREPACK_HOME:-/var/cache/robodocs-lab/corepack}"
    mkdir -p "$COREPACK_HOME"
    # 尽量复用 sudo 用户已经缓存的 pnpm 版本，避免因 corepack 默认版本
    # 与 pnpm-lock.yaml 不匹配而重新解析依赖。
    if [[ -n "$SUDO_HOME" && -d "$SUDO_HOME/.cache/node/corepack" ]]; then
      cp -a "$SUDO_HOME/.cache/node/corepack/." "$COREPACK_HOME/" \
        2>/dev/null || true
    fi

    if [[ -n "$PNPM_BIN" ]]; then
      if "$PNPM_BIN" install --frozen-lockfile; then
        "$PNPM_BIN" run build
      else
        printf '\npnpm 安装失败，回退到 npm。\n' >&2
        [[ -n "$NPM_BIN" ]] || die "pnpm 失败且未找到 npm。"
        "$NPM_BIN" install --no-audit --no-fund
        "$NPM_BIN" run build
      fi
    else
      [[ -n "$NPM_BIN" ]] || die "未找到可用的 npm 或 pnpm。"
      "$NPM_BIN" install --no-audit --no-fund
      "$NPM_BIN" run build
    fi
  )
  [[ -f "$APP_DIR/frontend/dist/index.html" ]] || die "前端构建失败：缺少 frontend/dist/index.html"
fi

# 5. 生成 MCP Token 环境文件
log "准备 MCP Token"
if ! grep -q '^MCP_TOKEN=.' "$ENV_FILE" 2>/dev/null; then
  token="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  umask 077
  {
    grep -v '^MCP_TOKEN=' "$ENV_FILE" 2>/dev/null || true
    printf 'MCP_TOKEN=%s\n' "$token"
  } > "$ENV_FILE.tmp"
  mv "$ENV_FILE.tmp" "$ENV_FILE"
  chown root:root "$ENV_FILE"
  chmod 0600 "$ENV_FILE"
  printf '已生成新的 MCP Token：%s\n' "$ENV_FILE"
else
  printf '沿用已有 MCP Token：%s\n' "$ENV_FILE"
fi
chown root:root "$ENV_FILE"
chmod 0600 "$ENV_FILE"
chown root:root "$ENV_DIR"
chmod 0750 "$ENV_DIR"

# 统一修正归属。config.toml 可能含模型名和路径，仅运行用户可读。
chown -R "$APP_USER:$APP_GROUP" "$APP_DIR"
chmod 0750 "$APP_DIR"
if [[ -f "$APP_DIR/config.toml" ]]; then
  chmod 0640 "$APP_DIR/config.toml"
fi

# 6. 安装 systemd 服务
log "安装 systemd 服务"
render() {
  local template="$1"
  local output="$2"
  mkdir -p "$(dirname "$output")"
  sed \
    -e "s|@APP_DIR@|$APP_DIR|g" \
    -e "s|@APP_USER@|$APP_USER|g" \
    -e "s|@APP_GROUP@|$APP_GROUP|g" \
    -e "s|@WEB_PORT@|$WEB_PORT|g" \
    -e "s|@MCP_PORT@|$MCP_PORT|g" \
    -e "s|@ENV_FILE@|$ENV_FILE|g" \
    -e "s|@SERVER_NAME@|$SERVER_NAME|g" \
    -e "s|@SSL_CERT@|$SSL_CERT|g" \
    -e "s|@SSL_KEY@|$SSL_KEY|g" \
    -e "s|@LOCATIONS@|$NGINX_SNIPPET|g" \
    "$template" > "$output.tmp"
  chmod 0644 "$output.tmp"
  mv "$output.tmp" "$output"
}

render "$SOURCE_DIR/deploy/systemd/robodocs-web.service" \
  /etc/systemd/system/robodocs-web.service
render "$SOURCE_DIR/deploy/systemd/robodocs-mcp.service" \
  /etc/systemd/system/robodocs-mcp.service

systemctl daemon-reload
systemctl enable robodocs-web.service robodocs-mcp.service
systemctl restart robodocs-web.service robodocs-mcp.service

# 7. 配置 Nginx
if ((WITH_NGINX)); then
  log "配置 Nginx"
  install -d -m 0755 /var/www/html
  backup=""
  snippet_backup=""
  if [[ -f "$NGINX_CONF" ]]; then
    backup="$NGINX_CONF.bak.$(date +%Y%m%d%H%M%S)"
    cp -a "$NGINX_CONF" "$backup"
  fi
  if [[ -f "$NGINX_SNIPPET" ]]; then
    snippet_backup="$NGINX_SNIPPET.bak.$(date +%Y%m%d%H%M%S)"
    cp -a "$NGINX_SNIPPET" "$snippet_backup"
  fi

  render "$SOURCE_DIR/deploy/nginx/robodocs-lab-locations.conf" \
    "$NGINX_SNIPPET"

  if [[ -n "$SSL_CERT" ]]; then
    log "启用 HTTPS：$SSL_CERT"
    nginx_template="$SOURCE_DIR/deploy/nginx/robodocs-lab-ssl.conf"
  else
    nginx_template="$SOURCE_DIR/deploy/nginx/robodocs-lab.conf"
  fi
  render "$nginx_template" "$NGINX_CONF"

  if ! nginx -t; then
    if [[ -n "$backup" ]]; then
      mv "$backup" "$NGINX_CONF"
    else
      rm -f "$NGINX_CONF"
    fi
    if [[ -n "$snippet_backup" ]]; then
      mv "$snippet_backup" "$NGINX_SNIPPET"
    else
      rm -f "$NGINX_SNIPPET"
    fi
    die "Nginx 配置校验失败，已恢复原配置。"
  fi
  systemctl enable nginx >/dev/null 2>&1 || true
  systemctl reload nginx 2>/dev/null || systemctl restart nginx
else
  log "已跳过 Nginx 配置（--no-nginx）"
fi

# 8. 可选：重建索引
if ((BUILD_INDEX)); then
  log "重建知识库索引（需要 Ollama 已启动）"
  if command -v runuser >/dev/null 2>&1; then
    runuser -u "$APP_USER" -- env \
      HOME="$APP_DIR" \
      XDG_CACHE_HOME="$APP_DIR/.cache" \
      RAG_CONFIG="$APP_DIR/config.toml" \
      "$APP_DIR/.venv/bin/python" "$APP_DIR/src/rag.py" index
  else
    sudo -u "$APP_USER" env \
      HOME="$APP_DIR" \
      XDG_CACHE_HOME="$APP_DIR/.cache" \
      RAG_CONFIG="$APP_DIR/config.toml" \
      "$APP_DIR/.venv/bin/python" "$APP_DIR/src/rag.py" index
  fi
fi

# 9. 健康检查
wait_http() {
  local url="$1"
  for _ in $(seq 1 30); do
    if curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}

log "检查服务状态"
if ! wait_http "http://127.0.0.1:$WEB_PORT/health"; then
  printf '\nWeb 服务启动失败，最近日志：\n' >&2
  journalctl -u robodocs-web.service -n 40 --no-pager >&2 || true
  exit 1
fi
if ! wait_http "http://127.0.0.1:$MCP_PORT/health"; then
  printf '\nMCP 服务启动失败，最近日志：\n' >&2
  journalctl -u robodocs-mcp.service -n 40 --no-pager >&2 || true
  exit 1
fi

log "部署完成"
if [[ -n "$SSL_CERT" ]]; then
  scheme="https"
else
  scheme="http"
fi
cat <<EOF

应用目录：$APP_DIR
运行用户：$APP_USER
Web 内部端口：127.0.0.1:$WEB_PORT
MCP 内部端口：127.0.0.1:$MCP_PORT
MCP 环境文件：$ENV_FILE
Nginx 配置：$NGINX_CONF

访问方式：
  Web：     $scheme://<服务器地址>/
  MCP：     $scheme://<服务器地址>/mcp
  MCP REST：$scheme://<服务器地址>/mcp-api/knowledge/search

查看 MCP Token：
  sudo grep '^MCP_TOKEN=' $ENV_FILE

常用命令：
  systemctl status robodocs-web robodocs-mcp --no-pager
  journalctl -u robodocs-web -f
  journalctl -u robodocs-mcp -f
  systemctl restart robodocs-web robodocs-mcp

注意：
  - 内部端口只监听 127.0.0.1，请通过 Nginx 访问；
  - 首次部署若没有索引，可执行：
      sudo -u $APP_USER $APP_DIR/.venv/bin/python $APP_DIR/src/rag.py index
    或在部署时加 --build-index。

EOF
