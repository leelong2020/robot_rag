---
title: "服务未启动排查示例"
status: draft
category: troubleshooting
tags: [demo, systemd, 排查]
---

# 服务未启动排查示例

本文只演示排查顺序，不包含具体设备参数。

## 1. 确认服务状态

```bash
systemctl status <service-name>
```

重点观察：

- `Active` 是 `active (running)` 还是 `failed`；
- 最近一次退出码；
- 是否有重复重启。

## 2. 查看服务日志

```bash
journalctl -u <service-name> --since "30 min ago"
```

如果日志很多，可以先看最后 100 行：

```bash
journalctl -u <service-name> -n 100 --no-pager
```

## 3. 检查依赖和配置

- 配置文件路径是否存在、权限是否正确；
- 依赖的服务是否已经启动；
- 设备节点或端口是否就绪；
- 磁盘空间和内存是否充足。

## 4. 验证修复

修改配置后先做语法检查，再重启服务：

```bash
systemctl restart <service-name>
systemctl status <service-name>
```

涉及重启、改网络、烧录等操作时，先确认影响范围并准备回滚方案。
