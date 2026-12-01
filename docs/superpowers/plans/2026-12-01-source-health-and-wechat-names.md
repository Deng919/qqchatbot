# 读取提醒与微信昵称 Implementation Plan

> For agentic workers: Execute task-by-task with native tools. Follow existing user authorization.

Goal: 本地来源解密/解析失败可见、可恢复、不反复弹窗；微信显示本地可取得昵称。

Architecture: 既有只读联系人库→源归档名称映射→Digest显示；只读状态汇总API→全局持续警示/去重弹窗，复用现有同步与异常入口。

Spec: docs/superpowers/specs/2026-12-01-source-health-and-wechat-names.md

## 任务

- [x] 先复现名称缺失，修改相邻archive.py和Digest collector/wechat.py，合成回归后部署源采集器并回填已有记录名称。
- [x] 先复现读取故障无提示，新增source_health模块/鉴权API与全局模板；覆盖分类、停更、恢复及不泄露私人信息。
- [x] 独立Playwright验证提醒、刷新去重、关闭/恢复和昵称布局；独立审查重要问题并修复。
- [x] 验收本轮消息和摘要入库及引用（16/16 个范围、49 份报告、6010 个同群引用），恢复自动任务，更新文档与记忆并完成构建部署。

- [x] 复现媒体协议XML被当作摘要正文，修正四类确认纯协议表示；同源旧记录修正及FTS更新，保留可见文字、转写及未验证格式；216项回归、独立审查、备份与990条修正/551条恢复验证通过。
