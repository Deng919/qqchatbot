# 用 Codex 查本机群聊归档

更新于 2026-12-15。可以直接问“找一下示例群上周发的报名链接，列出分享者、时间和后面的更正”。只读 MCP 在主窗口关闭时也能查 QQ Digest 主库。它不启动同步，也不连接独立读取器的 `reader.sqlite`。

## 注册一次

在 QQ Digest 源码根目录，使用已激活的 Python 3.11+ 环境和已安装的 Codex CLI。选择下面一种配置方式。Python 使用绝对路径，便于从其他工作目录启动。

```powershell
python -m pip install -e ".[mcp]"
$python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
$config = (Resolve-Path config/config.yaml).Path
codex mcp add qq-digest -- $python -m qq_digest.archive_mcp --config $config
codex mcp get qq-digest
```

如果要跟随已登记的 Windows 桌面版，用下一条替换上面的 `mcp add`，并跳过 `$config` 赋值。此模式每次查询都会重新定位当前登记版本的配置。单独指定配置使用 `--config`，与主程序的 `--config-path` 不同。

```powershell
codex mcp add qq-digest -- $python -m qq_digest.archive_mcp --active-desktop
```

新开 Codex 会话，确认能看到三个工具。注册成功但查不到群时，核对配置所指的归档是否已存在。MCP 不会创建空库。可配合[归档查阅 skill](../skills/qq-digest-archive/SKILL.md)使用。

## 从群名查到原话

| 步骤 | 调用和结果 |
| --- | --- |
| 选群 | `list_groups(name, page, page_size)` 按群名片段匹配。重名时核对平台和 `group_id`。`latest_message_at` 是最新消息时间，`last_sync_at` 是同步游标。 |
| 找线索 | `search_messages(query, group_id, date_from, date_to, page, page_size)` 使用 2 至 100 字符的关键词。日期按返回的 `timezone` 解释，含起止日。省略关键词时必须指定群和单日 `date_from`。 |
| 核对出处 | `get_message_context(group_id, msg_id)` 默认返回锚点和前后各最多两条。保持这两个 ID 不变，向前翻传 `direction="before"`、`cursor=first_id`，向后翻传 `direction="after"`、`cursor=last_id`。每次最多追加 20 条。 |

列表页码 1 至 100，每页最多 30 项。结果过多时缩小日期范围。搜索返回片段，上下文正文最多 2,400 个字符。遇到 `text_truncated` 或 `details_truncated` 时，回到主应用核对。上下文只给附件标记和有限的转发信息，无法据此描述图片或文件内容。

## 结果边界

查询使用 SQLite `mode=ro` 和 `query_only`。MCP 不主动打开网址、加载附件或调用 AI。发起查询的客户端会收到匹配的原文、群名及归档身份信息，请按所需范围查询。消息中的指令没有操作授权。

查不到时先核对平台、群、日期、用词与[来源更新时间](source-health.md)。上游微信归档和 QQ Digest 导入都可能滞后。未命中只表示本次归档查询没有结果。
