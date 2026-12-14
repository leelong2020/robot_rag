---
title: "示例知识库说明"
status: draft
category: demo
tags: [demo, 示例]
---

# 示例知识库说明

这个目录是一个**安全的演示知识库**，只包含通用操作思路，不包含任何真实设备参数、寄存器地址、烧录命令或厂商私有配置。

用途：

- 第一次运行项目时验证索引、检索和问答流程；
- 作为编写自己知识库的格式示例；
- 在 issue 或文档中复现问题时使用。

## 目录约定

```text
examples/demo-kb/
├── 01-getting-started/
│   └── overview.md
├── 02-troubleshooting/
│   └── service-not-running.md
└── 03-protocols/
    └── serial-checklist.md
```

每个 Markdown 文件可以在开头写 front matter：

```yaml
---
title: "文档标题"
status: draft
category: troubleshooting
tags: [demo, systemd]
---
```

`status` 可选 `unmarked`、`draft`、`verified`。示例内容请保持 `draft`，不要把它当成已验证的现场资料。

## 导入到自己的知识库

```bash
uv run python scripts/seed_demo.py --target rag_data/demo-kb
KB_DIR=rag_data/demo-kb uv run python src/rag.py index
```

或者直接把本目录复制到 `rag_data/robot-ops-kb/`，再执行索引。
