# QQ Digest 文档

更新于 2026-12-15。按当前工作分支维护。

## 从要做的事开始

| 目标 | 先看这里 |
| --- | --- |
| 快速了解怎么收消息、查分享、找发送者 | [项目首页](../README.md) |
| 运行源码、设置登录和后台更新 | [启动与配置](getting-started.md) |
| 选择桌面版、源码或独立分享包 | [发布与许可](PUBLIC_BETA.md) |
| 导入微信群、核对成员和来源 | [微信来源](wechat-sources.md) |
| 排查消息停更、导入为零或补导失败 | [来源状态](source-health.md) |
| 在 Codex 里查原话、找文件、更新群或保存原件 | [注册 MCP](archive-mcp.md) · [查阅 skill](../skills/qq-digest-archive/SKILL.md) |
| 在其他程序中读取 QQ 或微信、按需加载附件 | [Python 和 CLI 示例](qq-wechat-reader.md) |

## 理解整理结果

[选择群分类](ai/group-taxonomy.md) → [核对摘要](ai/summary-guidelines.md) → [审核重点信息](ai/candidate-criteria.md)。调整模型输入或输出字段时，另看[提示词与返回结构](ai/prompt-template.md)。

## 开发交接

从[项目记忆](../MEMORY.md)和[工作约定](../AGENTS.md)开始，再看[架构与数据流](current-state.md)、[维护重点](ROADMAP.md)。独立发布使用[分享版说明](../share/qq-wechat-reader-share-README.md)和[示例配置](../share/reader.example.json)。

## 历史资料

[设计与实施记录](superpowers/)、本目录按日期命名的审计和评审，以及[微信接入](verification-wechat-2026-11-22.md)、[来源状态](verification-source-health-2026-12-01.md)、[长摘要](verification-long-summary-2026-12-02.md)验收记录均保留原文。旧版截图、功能清单、路径和测试数字只适用于记录时的版本。遇到差异请按当前源码、实际运行版和对应配置分别核对。
