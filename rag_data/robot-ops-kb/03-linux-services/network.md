---
title: Linux 网络与设备配置
category: linux-services
tags: [linux, network, serial, can, udev]
applies_to: [robot-linux]
version: 0.1
owner: TBD
updated: 2026-10-19
status: draft
---

# Linux 网络与设备配置

## 网络信息

- 发行版/版本：
- 内核版本：
- 网络管理方式：NetworkManager / systemd-networkd / netifd / 其他
- 接口与用途：

```bash
ip addr
ip route
ip neigh
```

## 串口、CAN 与 udev

| 设备用途 | 实际设备路径 | 识别规则 | 权限/用户组 | 验证方式 |
|---|---|---|---|---|
| RFID | 待填写 | 待填写 | 待填写 | 待填写 |
| 调试串口 | 待填写 | 待填写 | 待填写 | 待填写 |
| CAN | 待填写 | 待填写 | 待填写 | 待填写 |

## 网络变更记录

每次更改前保存原配置；记录变更影响、验证结果及回滚命令。
