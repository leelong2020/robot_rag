# 安全说明

## 设计边界

RoboDocs Lab 按**本地单用户工具**设计：

- Web 页面和 `/api` 默认**没有登录与权限控制**；
- MCP 服务和 REST 接口使用 Token 鉴权；
- 默认配置只应监听 `127.0.0.1`。

不要在未加保护的情况下将 Web 服务或 API 直接暴露到公网。需要局域网或公网访问时，请参考
[`deploy/README.md`](deploy/README.md) 使用反向代理并叠加 VPN、HTTP Basic Auth、
统一认证网关或固定来源 IP 限制。

## 配置与敏感数据

- 不要提交 `config.toml`、`.env`、私钥、真实 Token 或真实运维资料；
- `config.toml` 中的 `[mcp] token` 建议使用随机值，可通过以下命令生成：

  ```bash
  python -c "import secrets; print(secrets.token_urlsafe(32))"
  ```

- 发布或打包前请确认不包含 `storage/`、`rag_data/**/imports/`、`config.toml`
  等本地数据目录。**推荐使用干净的 `git clone` 或 `git archive` 生成发布包**，
  不要直接压缩当前工作目录；
- 如果 Token 或凭据曾经出现在提交、日志、截图或公开渠道中，请立即轮换。

## 报告安全问题

如果你发现安全漏洞或敏感信息泄露风险，请不要公开提交包含利用细节或敏感数据的
Issue。请通过仓库托管平台的私密安全渠道联系维护者，并提供以下信息：

- 受影响的版本或提交；
- 复现步骤和影响范围；
- 建议的修复方式（如有）。

维护者会在确认问题后尽快响应并协调修复与披露。
