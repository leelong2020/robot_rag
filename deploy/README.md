# 部署到 /opt（systemd + Nginx）

本目录提供一套面向 Linux 服务器的部署脚本：

- 将程序安装到 `/opt/robodocs-lab`
- 使用独立系统用户 `robodocs` 运行
- 通过 systemd 守护 Web 和 MCP 两个进程
- 通过 Nginx 对外提供 Web、API 和 MCP
- Web 与 MCP 只监听 `127.0.0.1`，外部统一走 Nginx

## 前置条件

- 支持 systemd 的 Linux（Debian / Ubuntu / RHEL 系均可）
- `nginx`、`rsync`、`curl`
- [uv](https://docs.astral.sh/uv/)
- Node.js 与 `pnpm`（或 `npm`），用于构建前端
- Ollama 已启动，模型已准备：

> root 的 `PATH` 里没有 `uv` 时，脚本会自动查找当前 sudo 用户或常见系统路径下的
> uv；也可以使用 `--install-uv` 自动安装，或用 `UV_BIN` 指定绝对路径。
> Node.js 同理：脚本会自动查找 sudo 用户的 `~/.nvm/versions/node/*/bin`、
> `~/.volta/bin` 等目录。

```bash
ollama pull embeddinggemma-2:latest
ollama pull gemma4:12b
ollama pull glm-ocr:latest
ollama pull richardyoung/lightonocr-3-1b:latest
ollama pull tev1:4b
```

## 快速开始

在项目根目录执行：

```bash
sudo ./deploy/install.sh --server-name docs.example.com --build-index
```

如果只是用服务器 IP 访问：

```bash
sudo ./deploy/install.sh --build-index
```

默认会把本机所有非回环 IPv4 写入 Nginx 的 `server_name`，因此
`192.0.2.10`、`203.0.113.20` 等多个网卡地址都可以访问。

如果需要同时支持域名和指定网卡：

```bash
sudo ./deploy/install.sh \
  --server-name "docs.example.com 192.0.2.10 203.0.113.20" \
  --build-index
```

### 国内网络环境

部署脚本会优先使用系统已有的 Python（要求 >= 3.11），通常不会下载 uv 托管的
Python。如果确实需要下载 Python 或从 PyPI 安装依赖，可以加 `--cn-mirror`：

```bash
sudo ./deploy/install.sh --cn-mirror --build-index
```

该参数会设置：

```text
UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
UV_PYTHON_INSTALL_MIRROR=https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone/
UV_HTTP_TIMEOUT=120
```

也可以自定义镜像或指定 Python 解释器：

```bash
sudo \
  PYPI_INDEX=https://mirrors.aliyun.com/pypi/simple/ \
  PYTHON_INSTALL_MIRROR=https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone/ \
  PYTHON_BIN=/usr/bin/python3 \
  ./deploy/install.sh --cn-mirror
```

如果系统 Python 低于 3.11，脚本会让 uv 把托管 Python 安装到
`/opt/robodocs-lab/.python`，而不是下载到 root 的 home 目录。

如果走 HTTP 代理而不是镜像，使用 `sudo env` 显式传入代理变量：

```bash
sudo env \
  HTTP_PROXY=http://127.0.0.1:7890 \
  HTTPS_PROXY=http://127.0.0.1:7890 \
  ./deploy/install.sh --build-index
```

`uv` 会自动读取 `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY`。

首次部署会：

1. 创建 `robodocs` 系统用户；
2. 同步代码到 `/opt/robodocs-lab`；
3. 安装 Python 依赖；
4. 构建前端 `frontend/dist`；
5. 生成 MCP Token 到 `/etc/robodocs-lab/mcp.env`；
6. 按 Ollama 实际已安装模型校准 `embed_model` / `chat_model`；
7. 安装并启动 `robodocs-web.service` 和 `robodocs-mcp.service`；
8. 写入并校验 `/etc/nginx/conf.d/robodocs-lab.conf`；
9. 可选地重建知识库索引。

## 可用参数

```text
--app-dir DIR        安装目录，默认 /opt/robodocs-lab
--user USER          systemd 运行用户，默认 robodocs
--web-port PORT      Web 内部端口，默认 8010
--mcp-port PORT      MCP 内部端口，默认 61122
--server-name NAME   Nginx server_name，默认自动检测本机全部 IPv4；
                     多个名称用空格分隔，例如 "docs.example.com 203.0.113.20"
--skip-frontend      跳过前端构建（要求已有 frontend/dist）
--build-index        部署完成后重建知识库索引（需要 Ollama）
--no-nginx           只安装 systemd 服务，不写 Nginx 配置
--install-uv         找不到 uv 时自动安装到 /root/.local/bin
--cn-mirror          使用国内 PyPI 和 Python 下载镜像
--ssl-cert PATH      SSL 证书链文件（fullchain.pem）
--ssl-key PATH       SSL 私钥文件（privkey.pem）
```

也可以使用环境变量：

```bash
sudo APP_DIR=/opt/robodocs-lab WEB_PORT=8010 MCP_PORT=61122 \
  ./deploy/install.sh --server-name docs.example.com
```

## 部署后的目录

```text
/opt/robodocs-lab/                 程序与虚拟环境
  config.toml                      生产配置，首次部署从 config.example.toml 复制
  rag_data/                        知识库原始文档
  storage/                         索引、导入备份、版本与回收站
  frontend/dist/                   前端构建产物
  .venv/                           Python 虚拟环境

/etc/robodocs-lab/mcp.env          MCP Token（root 600）
/etc/systemd/system/robodocs-web.service
/etc/systemd/system/robodocs-mcp.service
/etc/nginx/conf.d/robodocs-lab.conf
```

重新部署时，脚本会保留已有的 `config.toml`、`rag_data/` 和 `storage/`。

## 访问方式

Web：

```text
http://<服务器地址>/
```

MCP：

```text
http://<服务器地址>/mcp
```

MCP REST 接口通过 `/mcp-api/` 前缀访问，例如：

```text
http://<服务器地址>/mcp-api/knowledge/search
http://<服务器地址>/mcp-api/documents/parse
```

MCP 调用需要 Token：

```bash
sudo grep '^MCP_TOKEN=' /etc/robodocs-lab/mcp.env
```

> 如果 `/mcp` 返回 `421 Invalid Host header`，说明请求绕过了 Nginx 的
> Host 改写，或手工改过配置。项目自带的 Nginx 片段会把 `/mcp` 的
> `Host` 固定为 `127.0.0.1:<MCP_PORT>`；直连场景请把客户端使用的
> IP 加入 `config.toml` 的 `[mcp] allowed_hosts`（支持 `IP:*`）。

然后：

```bash
curl -s -X POST http://127.0.0.1:61122/knowledge/search \
  -H "Authorization: Bearer <token>" \
  -H 'Content-Type: application/json' \
  -d '{"question":"RFID 没有数据如何排查？"}'
```

## 服务管理

```bash
systemctl status robodocs-web robodocs-mcp --no-pager
systemctl restart robodocs-web robodocs-mcp
systemctl stop robodocs-web robodocs-mcp

journalctl -u robodocs-web -f
journalctl -u robodocs-mcp -f
```

## 验证 MCP 服务

项目自带真实连接验证脚本。部署后可以用 root 读取
`/etc/robodocs-lab/mcp.env` 并执行：

```bash
sudo /opt/robodocs-lab/.venv/bin/python \
  /opt/robodocs-lab/scripts/verify_mcp.py
```

经 Nginx/HTTPS 验证：

```bash
sudo /opt/robodocs-lab/.venv/bin/python \
  /opt/robodocs-lab/scripts/verify_mcp.py \
  --url https://docs.example.com/mcp \
  --rest-base https://docs.example.com/mcp-api
```

脚本会检查 Token、HTTP 健康检查、MCP initialize、`tools/list`、资源读取、
`parse_document` 和 `search_knowledge`。加 `--with-llm` 可额外验证摘要、
字段抽取和分类，加 `--ocr-image page.png` 可验证 OCR。

修改 `config.toml` 后重启对应服务：

```bash
sudo systemctl restart robodocs-web robodocs-mcp
```

## 更新部署

拉取或上传新代码后，在项目根目录重新执行：

```bash
sudo ./deploy/install.sh --server-name docs.example.com
```

如需更新索引：

```bash
sudo ./deploy/install.sh --server-name docs.example.com --build-index
```

## 配置 HTTPS

部署脚本支持直接使用已有证书，并会自动切换到 HTTPS 模板：

```bash
sudo ./deploy/install.sh \
  --server-name docs.example.com \
  --ssl-cert /etc/letsencrypt/live/docs.example.com/fullchain.pem \
  --ssl-key /etc/letsencrypt/live/docs.example.com/privkey.pem \
  --build-index
```

启用后会生成 `robodocs-lab-ssl.conf`：

- `80` 端口保留 `/.well-known/acme-challenge/`，其余请求 `301` 到 HTTPS；
- `443` 端口启用 TLSv1.2 / TLSv1.3；
- MCP 和 REST 路由与 HTTP 版本一致。

重新部署时请继续传入相同的 `--ssl-cert` / `--ssl-key`，否则会回到 HTTP 配置。

### 使用 Let's Encrypt / certbot

先按 HTTP 方式部署，让 80 端口可访问：

```bash
sudo ./deploy/install.sh --server-name docs.example.com
```

安装 certbot 并申请证书：

```bash
sudo apt install certbot
sudo mkdir -p /var/www/html
sudo certbot certonly --webroot -w /var/www/html -d docs.example.com
```

然后带证书重新部署：

```bash
sudo ./deploy/install.sh \
  --server-name docs.example.com \
  --ssl-cert /etc/letsencrypt/live/docs.example.com/fullchain.pem \
  --ssl-key /etc/letsencrypt/live/docs.example.com/privkey.pem
```

续期：

```bash
sudo certbot renew --deploy-hook "systemctl reload nginx"
```

### 使用 IP 和自签名证书

公网 CA 通常不给内网 IP 签发证书。局域网可以生成带 IP SAN 的自签名证书：

```bash
sudo openssl req -x509 -nodes -newkey rsa:2048 -days 3650 \
  -keyout /etc/ssl/private/robodocs-lab.key \
  -out /etc/ssl/certs/robodocs-lab.crt \
  -subj "/CN=robodocs-lab" \
  -addext "subjectAltName=IP:192.0.2.10,IP:203.0.113.20"

sudo chmod 600 /etc/ssl/private/robodocs-lab.key
```

然后部署：

```bash
sudo ./deploy/install.sh \
  --server-name "192.0.2.10 203.0.113.20" \
  --ssl-cert /etc/ssl/certs/robodocs-lab.crt \
  --ssl-key /etc/ssl/private/robodocs-lab.key \
  --build-index
```

浏览器会提示证书不受信任，需要把自签名证书导入客户端信任库，或改用域名 +
Let's Encrypt。

> 证书的 SAN 必须覆盖 `--server-name` 中的全部域名/IP，否则浏览器会报
> 主机名不匹配。

如果不使用部署脚本，可以直接参考
`deploy/nginx/robodocs-lab-ssl.conf` 和
`deploy/nginx/robodocs-lab-locations.conf` 手工配置。

## 安全提示

Web 页面和 `/api` **没有登录与权限控制**，MCP 只依靠 Token 鉴权。公网部署时至少
选择一种保护方式：

- 只允许内网、VPN 或固定来源 IP 访问；
- 给 Nginx 增加 HTTP Basic Auth；
- 在 Nginx 前面再加一层统一认证网关。

Basic Auth 示例（先安装 `apache2-utils`）：

```bash
sudo htpasswd -c /etc/nginx/.htpasswd yourname
```

然后在 `server { ... }` 中加入：

```nginx
auth_basic "RoboDocs Lab";
auth_basic_user_file /etc/nginx/.htpasswd;
```

如果 MCP 需要给外部客户端调用，建议为 MCP 单独使用一个 server 块或路径规则，
避免把 Web 的 Basic Auth 也套到 MCP 客户端上。

## 卸载

```bash
sudo systemctl disable --now robodocs-web robodocs-mcp
sudo rm -f /etc/systemd/system/robodocs-web.service
sudo rm -f /etc/systemd/system/robodocs-mcp.service
sudo rm -f /etc/nginx/conf.d/robodocs-lab.conf
sudo rm -rf /etc/robodocs-lab
sudo rm -rf /opt/robodocs-lab
sudo userdel robodocs 2>/dev/null || true
sudo systemctl daemon-reload
sudo nginx -t && sudo systemctl reload nginx
```

## 排查

- **`uv: command not found`**：脚本会自动尝试 `PATH`、`/usr/local/bin/uv`、
  `/usr/bin/uv`、`/root/.local/bin/uv`，以及 `sudo` 发起用户的
  `~/.local/bin/uv`。如果仍未找到，可以：

  ```bash
  # 1. 复用当前用户的 uv
  sudo env PATH="$PATH" ./deploy/install.sh

  # 2. 复制已有 uv 到系统路径
  sudo install -m 0755 "$(command -v uv)" /usr/local/bin/uv

  # 3. 使用官方脚本安装
  curl -LsSf https://astral.sh/uv/install.sh \
    | sudo env INSTALLER_NO_MODIFY_PATH=1 sh

  # 4. 交给部署脚本自动安装
  sudo ./deploy/install.sh --install-uv

  # 5. 直接指定 uv 路径
  sudo UV_BIN=/path/to/uv ./deploy/install.sh
  ```

  脚本内部会使用绝对路径调用 uv，因此 root 的 `PATH` 没有包含 uv 也不影响后续
  `uv sync`。

- **`未找到 pnpm 或 npm`**：同样是 sudo 重置 PATH 导致的。脚本会自动查找
  sudo 用户的 nvm/volta 环境；也可以显式指定：

  ```bash
  sudo NODE_BIN_DIR=/home/<用户>/.nvm/versions/node/v24.12.0/bin \
    ./deploy/install.sh
  ```

  或者使用已有前端产物跳过构建：

  ```bash
  sudo ./deploy/install.sh --skip-frontend
  ```

  root 下通过 corepack 调用 pnpm 时，脚本会复用 sudo 用户的 corepack 缓存，
  并设置 `COREPACK_ENABLE_DOWNLOAD_PROMPT=0`；如果 pnpm 安装失败，会自动回退
  到 npm。
- **页面返回 503**：前端没有构建成功。检查 `frontend/dist/index.html`，或重新执行
  不带 `--skip-frontend` 的部署。
- **Web 能打开但检索不可用**：还没有索引。执行：

  ```bash
  sudo -u robodocs /opt/robodocs-lab/.venv/bin/python \
    /opt/robodocs-lab/src/rag.py index
  ```

- **索引报 `model 'xxx' not found`**：配置文件里的模型名与 `ollama list` 不一致。
  部署脚本会自动校准一次，也可以手动执行：

  ```bash
  python3 deploy/repair_models.py /opt/robodocs-lab/config.toml
  sudo systemctl restart robodocs-web robodocs-mcp
  ```

- **MCP 返回 401**：请求头缺少或写错了 Token。Token 在
  `/etc/robodocs-lab/mcp.env`。
- **Nginx 502**：检查 `systemctl status robodocs-web robodocs-mcp`，确认内部端口
  `8010` 和 `61122` 已启动。
- **SELinux 环境 Nginx 502**：允许 Nginx 连接本地端口：

  ```bash
  sudo setsebool -P httpd_can_network_connect 1
  ```

- **Nginx 413**：上传文件超过 `client_max_body_size`，按需调整
  `/etc/nginx/conf.d/robodocs-lab.conf`。
