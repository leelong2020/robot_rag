# systemd 服务资料

将实际使用的 unit 文件、依赖关系和配置说明放在本目录。提交前请删除密码、令牌、私钥、内网敏感地址等信息。

## 建议每个服务记录

- 服务用途和启动用户
- `ExecStart`、工作目录和环境变量来源
- `After` / `Wants` / `Requires` 等依赖
- 设备权限和 udev 规则
- 日志查看命令
- 变更原因、验证方法和回滚方式

## 导出服务配置

```bash
systemctl cat <service-name>
systemctl show <service-name> --no-pager
```

导出前检查输出中是否含敏感信息。
