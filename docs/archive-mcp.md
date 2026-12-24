# 用 Codex 查独立群聊归档

更新于 2026-12-15。

日常的 `qq-digest` MCP 注册名指向 `qq_wechat_reader.archive_mcp`。它与独立定时导入共用 `reader.sqlite`，无需运行 QQ Digest、打开桌面窗口或配置旧项目。旧桌面主库保留为已有报告和历史资料的来源。

## 注册独立 MCP

先按[独立读取器指南](qq-wechat-reader.md)准备含 `store_path` 的 JSON 配置并完成首次导入。安装可选依赖后注册。

```powershell
python -m pip install -e ".[mcp]"
qq-wechat-reader --config reader.json sync
$readerConfig = (Resolve-Path reader.json).Path
codex mcp add qq-digest -- python -m qq_wechat_reader.archive_mcp --config $readerConfig
```

已有同名服务时，在 Codex 的 MCP 设置里替换命令和配置参数。新开会话读取变更后的工具签名。日期按返回的 `timezone` 解释。群 ID 使用字符串，与 `source_id` 一起定位。

| 操作 | 工具 |
| --- | --- |
| 选群、核对近期记录 | `list_groups` |
| 查原话或翻一个群的一天 | `search_messages` |
| 按发送者、文件名、后缀或链接找分享 | `search_shares` |
| 查同群原话和相邻发言 | `get_message_context` |
| 把指定群的现有来源载入独立库 | `update_messages` |
| 保存指定附件的已校验本机副本 | `download_attachment` |
| 拉起独立导入任务 | `start_collection` |

查分享用起止日期、`kind`、`query`、`sender` 或 `extension` 限定范围。查单日时，分享搜索传相同起止日。上下文保持同一 `source_id`、`group_id`、`msg_id`，用 `first_id` 或 `last_id` 作翻页游标。查看附近发言时，留意更正或补充。

补导日期含首尾，返回已写入和去重条数。QQ 来源是已可读取的本地数据，微信来源是既有上游归档。开始计划只触发 Windows 的 `QQWeChatReader-ArchiveImport`，随后以实际导入记录为准。QQ 文件源要有新的可读数据，才能导入新的 QQ 消息。微信原始采集仍由它自己的任务运行。

下载时提供包含 `attachment_id` 的原消息定位。仅当本机副本存在且校验一致才保存。QQ 在配置允许的 `attachment_roots` 内取原件，微信查已配置账号的本地文件目录。MCP 不从网址下载，缺失、过期或加密图片不会伪装为下载成功。保存位置由 `download_dir` 控制，同名文件不会覆盖。

## 旧 QQ Digest 归档兼容

旧的 `python -m qq_digest.archive_mcp --config ...` 可显式相连，继续提供原有的六个归档查阅、补导和下载工具。它的启动工具已移除。本机默认只注册独立版本。

要把已有群聊历史带到独立库，使用 [历史复制脚本](../scripts/copy_digest_history_to_reader.py)。它用只读连接访问主库并复制到独立库，保留原消息 ID、群和已记录的发送者字段。QQ 与微信分别映射到相应来源。主库和独立库没有自动互写。
