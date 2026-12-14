---
title: RK3588/IMB3588 烧录前置条件
category: flashing
tags: [rk3588, imb3588, flashing, usb-driver]
applies_to: [IMB3588]
version: 0.1
owner: TBD
updated: 2026-10-19
status: draft
---

# RK3588/IMB3588 烧录前置条件

## 1. 目标信息

- 目标板卡/硬件版本：
- 当前系统：
- 目标镜像名称与版本：
- 目标存储：eMMC / microSD / NVMe / 其他
- 主机系统：Windows / Linux
- 是否允许清除目标存储数据：是 / 否（必须确认）

## 2. 烧录工具

| 工具 | 版本 | 获取来源 | 用途 | 已验证 |
|---|---|---|---|---|
| 厂商推荐工具 | 待确认 | 厂商官方资料 | 烧录/恢复 | 否 |
| USB 驱动 | 待确认 | 厂商/工具包 | Loader/Maskrom 设备识别 | 否 |
| Loader 文件 | 待确认 | 优先使用板卡厂商提供的匹配文件 | 与目标板卡建立烧录连接 | 否 |

> 不要仅凭 SoC 型号推断 Loader 一定兼容。应核对板卡厂商、DDR 配置、工具版本和官方说明。

## 3. 镜像校验

记录下载来源、文件名、版本、文件大小及校验值。校验算法和数值必须来自实际计算或可信发布渠道。

```bash
# Linux 示例：计算 SHA-256
sha256sum <镜像文件路径>
```

Windows 可使用：

```powershell
Get-FileHash .\<镜像文件名> -Algorithm SHA256
```

## 4. 烧录前检查清单

- [ ] 已备份目标设备重要数据
- [ ] 已确认目标存储与分区方案
- [ ] 已核对镜像适用于该板卡
- [ ] 已核对 Loader/驱动/工具版本
- [ ] 已准备可靠 USB 数据线和稳定供电
- [ ] 已记录恢复路径
