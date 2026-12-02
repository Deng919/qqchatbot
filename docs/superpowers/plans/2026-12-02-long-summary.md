# Long Summary Implementation Plan

目标是取消整份报告的硬性总量限制，保留原消息引用与简洁入口。沿用现有 Python、Cockpit、SQLite、FastAPI 和 Markdown。

设计见 [长摘要设计](../specs/2026-12-02-long-summary.md)。重要验证包括超总上下文的累计输出、截断恢复、跨段引用隔离、单条公告补查、旧报告兼容和展开后最后一个条目。

- [x] 为分段汇编、候选超过旧上限、漏项补查及长度截断添加失败测试。
- [x] 更新 `summary.py`、`ai/client.py`、`prompt_builder.py`，逐段审查与汇编，按原有预算核算调用。
- [x] 将通知加入 `group_summary.py`、`reports.py`、`report_sources.py`，兼容旧报告。报告页长区块可展开。
- [x] 跑专项回归和独立浏览器验收，审查高风险边界，更新项目记忆，构建本地程序并推送工作分支。
