# QQ Digest 文档

更新于 2026-12-15。先看[当前架构](current-state.md)，再按任务进入对应页面。

## 现在使用

| 任务 | 文档 |
| --- | --- |
| 快速运行和理解项目 | [项目首页](../README.md) |
| 收集、归档和读取 QQ / 微信消息 | [独立读取器](qq-wechat-reader.md) |
| 单独读取 Discord Desktop 缓存 | [Discord Desktop Reader](../discord_desktop_reader/README.md) |
| 在 Codex 查找、更新、下载和添加群 | [MCP 指南](archive-mcp.md) |
| 配置微信上游和附件来源 | [微信来源](wechat-sources.md) |
| 排查来源停更或导入失败 | [来源状态](source-health.md) |
| 查看当前范围和后续工作 | [维护重点](ROADMAP.md) |
| 交接开发 | [项目记忆](../MEMORY.md) 与 [AGENTS](../AGENTS.md) |
| 构建独立分享包 | [公开版说明](PUBLIC_BETA.md) |

## 界面整理

QQ Digest 的界面围绕四件事组织。

1. 收集结果，查看群、时间、发送者和原始消息
2. 上下文核对，查看前后发言、链接、文件和图片引用
3. 摘要阅读，查看事件、变化和来源
4. 资料整理，收藏重点、审核候选并按需保存到 MyCortex

摘要、候选和资料都必须能回到原始消息。消息来源不完整时，界面显示来源状态，不把推断写成原文。

## 历史资料

`docs/superpowers/` 和按日期命名的验收、设计、审计文档保留原文。它们用于追溯当时的决定，不作为当前功能清单。当前实现以源码、配置和本页列出的文档为准。
