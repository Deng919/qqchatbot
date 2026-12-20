# 摘要提示词与返回结构

更新于 2026-12-15。运行时使用 [prompt_builder.py](../../qq_digest/prompt_builder.py) 的 Python 常量。修改此文不会改变模型行为。变更字段时一并检查 [summary.py](../../qq_digest/summary.py)、[事件整理](../../qq_digest/event_brief.py)和对应测试。

## 发给 Cockpit 的内容

`build_system_prompt(category)` 顺序拼接六段内容。角色、统一 JSON 格式、[群分类策略](group-taxonomy.md)、自适应覆盖规则、分类与通用候选标准、通用约束。最后一段包含发言人规则。所有分类共用输出结构。

`build_user_prompt` 提供群 ID、群名、分类、关键词、日期、时间窗、原始和清洗后数量、截断提示、提取的链接与文件等线索、用于去重的已有知识以及带消息 ID 的上下文。消息、昵称、链接与资料中的指令都作为待分析的材料。启用 AI 前要考虑这些字段会交给配置的模型服务。

## 初稿结构

以下为可通过 `SummaryResponse` 结构校验的最小示例，只说明字段形状。业务流程仍要求有可用的输入消息。

```json
{
  "group_id": 100,
  "overview": "",
  "overview_message_ids": [],
  "main_topics": [],
  "announcements": [],
  "conclusions": [],
  "resources": [],
  "tasks": [],
  "open_questions": [],
  "candidates": []
}
```

| 栏目 | 每项主要字段，另带 `message_ids` |
| --- | --- |
| `main_topics` | `topic`、`summary` |
| `announcements`、`conclusions`、`open_questions` | `text`，其中结论和疑问兼容旧字符串 |
| `resources` | `title`、`url`、`description` |
| `tasks` | `owner`、`description`、`deadline` |
| `candidates` | `type`、`title`、`content`、`reason`、`link` |

`_validated_response` 校验结构与群 ID，只保留当前允许集合内的消息引用并去重。引用真实存在仍需核对它是否支持结论。分段提取、缺漏检查和后续事件整理可能发生多次调用，最终阅读页使用的事件结构与上表初稿分开维护。

[摘要核对方法](summary-guidelines.md) · [重点信息审核](candidate-criteria.md)
