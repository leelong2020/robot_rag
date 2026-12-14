---
title: 故障排查速查表
category: troubleshooting
tags: [troubleshooting, index]
applies_to: [robot-linux, IMB3588]
version: 0.1
owner: TBD
updated: 2026-10-19
status: draft
---

# 故障排查速查表

| 症状 | 可能原因（待验证） | 首先检查 | 对应文档 |
|---|---|---|---|
| 烧录工具识别不到设备 | 模式、线缆、驱动、接口或 Loader 不匹配 | 主机 USB 设备列表、工具日志、厂商流程 | [烧录流程](../02-flashing/rk3588/flash-procedure.md) |
| RFID 无数据 | 供电、线缆、串口路径、参数或协议配置 | `ls -l /dev/tty*`、服务日志、串口参数 | [RFID 帧格式](../04-protocols/rfid/frame-format.md) |
| 开机后服务未启动 | unit 配置、依赖、权限或启动超时 | `systemctl status <service>`、`journalctl -u <service>` | [服务总表](../03-linux-services/inventory.md) |
| AutoSSH 隧道未建立 | 网络、认证、远端端口、服务参数 | unit 状态、脱敏后的日志、SSH 连通性 | [服务总表](../03-linux-services/inventory.md) |

## 使用说明

- 表中原因是排查方向，不是已确认根因。
- 故障解决后，新增 playbook 并回填验证结果。
