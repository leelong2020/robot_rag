---
title: Linux 服务总表
category: linux-services
tags: [linux, systemd, services, inventory]
applies_to: [robot-linux]
version: 0.1
owner: TBD
updated: 2026-10-19
status: draft
---

# Linux 服务总表

| 服务名 | 用途 | 端口/设备 | 依赖 | 状态检查 | 日志命令 | 负责人/备注 |
|---|---|---|---|---|---|---|
| `robot-bringup.service` | 机器人主启动（示例） | 待填写 | 待填写 | `systemctl status robot-bringup.service` | `journalctl -u robot-bringup.service -f` | 示例，需核实 |
| `rfid-bridge.service` | RFID 串口桥接（示例） | `/dev/ttyUSB*`（实测确认） | udev 规则（如适用） | `systemctl status rfid-bridge.service` | `journalctl -u rfid-bridge.service -f` | 示例，需核实 |
| `autossh-tunnel.service` | AutoSSH 反向隧道（若设备存在） | 远端转发端口以配置为准 | 网络、SSH 密钥/配置 | `systemctl status autossh-tunnel.service` | `journalctl -u autossh-tunnel.service -f` | 敏感字段应脱敏 |

> 表中服务名仅为整理示例。请用目标设备上的 `systemctl list-unit-files --type=service` 和实际 unit 文件核对。

## 常用诊断命令

```bash
systemctl --failed
systemctl list-units --type=service --state=running
systemctl status <service-name>
journalctl -u <service-name> --since "30 min ago"
```
