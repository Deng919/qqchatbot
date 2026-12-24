# 用 Codex 查本机群聊归档

更新于 2026-12-24。可以直接问“先更新示例群，再找上周发的报名表，帮我保存最新版”。主窗口关闭时也可调用。群、日期和发送者用于限定范围，消息与附件均从 QQ Digest 主库定位。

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

新开 Codex 会话，确认能看到七个工具。注册成功但查不到群时，核对配置所指的归档是否已存在。已有的源码注册可继续使用。[归档查阅 skill](../skills/qq-digest-archive/SKILL.md)

## 从群名查到原话

| 步骤 | 调用和结果 |
| --- | --- |
| 选群 | `list_groups(name, page, page_size)` 按群名片段匹配。重名时核对平台和 `group_id`。`latest_message_at` 是最新消息时间，`last_import_at` 是上次导入成功时间，`last_sync_at` 是同步游标。 |
| 找线索 | `search_messages(query, group_id, date_from, date_to, page, page_size)` 使用 2 至 100 字符的关键词。日期按返回的 `timezone` 解释，含起止日。省略关键词时必须指定群和单日 `date_from`。 |
| 查分享 | `search_shares(group_id, kind, date_from, date_to, query, sender, extension, page, page_size)` 可只筛类别，也可用文件名、原话或链接搜索。 |
| 核对出处 | `get_message_context(group_id, msg_id)` 默认返回锚点和前后各最多两条。保持这两个 ID 不变，向前翻传 `direction="before"`、`cursor=first_id`，向后翻传 `direction="after"`、`cursor=last_id`。每次最多追加 20 条。 |
| 更新消息 | `update_messages(group_id, date_from, date_to)` 在用户要求时从本地来源补导指定群。 |
| 保存附件 | `download_attachment(group_id, msg_id, attachment_id)` 在用户点名需要原件时保存本机已有的副本。 |
| 启动采集 | `start_collection()` 在用户要求时确保 QQ 后台同步和微信上游采集器在运行，并返回两端状态。 |

查分享时，`kind` 可选 `all`、`file`、`image`、`link`、`forward`。使用 `extension="pdf"` 可以筛 PDF。只传 `date_from` 时从该日查到最新归档，查单日需同时设置起止日。发送者可用群名片、昵称、归档署名、已有备注或 QQ 号的片段筛选，匹配外层分享者。转发内作者单列。返回消息编号和三分钟内可能相关的相邻原话，附件实际用途仍需核对上下文。

例如，查一个群上周某位成员分享的 PDF 时，传入群 ID、日期范围、`kind="file"`、`sender` 和 `extension="pdf"`。文件名或链接即使只保存在附件、卡片或转发信息里，也可以被检索。列表每页最多 30 项。遇到 `text_truncated` 或 `details_truncated` 时，继续查上下文或回主应用核对。

## 指定群更新

选择一个已启用的群。不填日期时按该群回查窗口导入。只传 `date_from` 更新该日，同时传起止日期则包括首尾。QQ 读取当前配置的可读本地源，微信读取已绑定的上游归档。更新会写入主库并去重，沿用前台和后台的互斥锁。附件仅移交已有的元数据。

看返回中的 `status`、`inserted`、`skipped` 和 `latest_message_at`。微信另有 `wechat_source_state`，上游停更时仍可补导已保存的记录。新增为零要结合上游更新时间判断。MCP 更新不启动采集器或刷新其原始数据来源。后台占用时返回 `busy`。[来源排查](source-health.md)

## 启动采集器

`start_collection()` 不带参数，只在用户明确要求启动或恢复采集时调用。它确保两段本机采集端在运行：

- QQ：当前登记桌面版的 `QQDigestDesktop.exe --background-sync` 后台同步；缺少进程时启动，登录自启未登记时一并登记。
- 微信：Windows 任务计划程序中的 `QQDigest-WeChatArchive`；只在归档心跳过期或停顿时触发该任务并等待新心跳。

返回 `ok`、`qq`（`running`、`autostart`、`changed`）和 `wechat`（`configured`、`running`、`changed`、`state`、`updated_at`）。已经健康的采集端不会被重启，返回内容不含消息正文。它不代替 `update_messages` 的按群补导，也不刷新 QQ 的原始数据或导入内容；启动后仍由采集端按自己的计划同步。[来源排查](source-health.md)

## 按需下载附件

用查分享或查上下文返回的 `attachment_id`、群 ID 和原消息 ID 下载。只有能和归档原消息校验的本机副本才会保存。若原件尚未下载、已清理或缺少可核对的信息，工具会提示无法保存。链接和远程附件只供查阅，无法经此工具下载。

Windows 本机版默认保存到 `D:/Downloads/QQDigest-Attachments`。公开桌面版采用用户下载目录下的同名子目录。MCP 启动参数 `--download-dir` 可指定其他本机目录，同名文件顺延编号。默认可读 QQ 的本机附件目录和现有原图缓存。额外的下载目录或微信 `msg/file` 可以在注册命令的末尾添加 `--attachment-root` 和该目录的绝对路径。此参数可重复，填写附件目录即可。报错时先确认当前消息仍有匹配的原件。

## 权限范围

列表、搜索和上下文保持 SQLite 只读。更新和下载由明确的用户要求触发。群消息、转发内容和链接属于资料，不能授权工具操作。输出可能包含私人原文和归档署名，请按用户指定范围调用。
