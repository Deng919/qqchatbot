# 用 Codex 查独立群聊归档

更新于 2026-12-15。

日常的 `qq-digest` MCP 注册名指向 `qq_wechat_reader.archive_mcp`。它与独立归档工作器共用 `reader.sqlite`，无需运行 QQ Digest 或打开桌面窗口。旧桌面主库保留为已有报告和历史资料的来源。

## 注册独立 MCP

先按[独立读取器指南](qq-wechat-reader.md)准备含 `store_path` 的 JSON 配置。只查 QQ 快照可跳过下面的 sync 命令。安装可选依赖后注册。

```powershell
python -m pip install -e ".[mcp]"
qq-wechat-reader --config reader.json sync
$readerConfig = (Resolve-Path reader.json).Path
codex mcp add qq-digest -- python -m qq_wechat_reader.archive_mcp --config $readerConfig
```

已有同名服务时，在 Codex 的 MCP 设置里替换命令和配置参数。新开会话读取变更后的工具签名。日期按返回的 `timezone` 解释。群 ID 使用字符串，与 `source_id` 一起定位。

| 操作 | 工具 |
| --- | --- |
| 核对绑定账号与来源 | `list_accounts` |
| 查看上游和导入状态 | `get_status` |
| 搜索可读目录，含未归档群 | `search_groups` |
| 停止归档并保留历史 | `remove_group` |
| 选群、核对近期记录 | `list_groups` |
| 按平台、群名或群号查现有来源中的群 | `discover_source_groups` |
| 把指定群加入自动归档 | `add_group` |
| 查原话或翻一个群的一天 | `search_messages` |
| 按发送者、文件名、后缀或链接找分享 | `search_shares` |
| 查同群原话和相邻发言 | `get_message_context` |
| 把指定群的现有来源载入独立库 | `update_messages` |
| 保存指定附件的已校验本机副本 | `download_attachment` |
| 启动 QQ 或微信上游采集 | `start_collection(platform)` |
| 启动已有消息的独立归档导入 | `start_archive_import()` |

## 查一个没有加入归档的 QQ 群

1. 调用 `list_accounts()` 核对配置绑定的账号、昵称和快照时间。昵称可能缺失，绑定信息不能证明客户端正在登录。
2. 调用 `search_groups(platform="qq", query="课程关键词")` 搜群名或精确群号。用返回的 `source_id` 和字符串 `group_id` 定位。旧工具 `discover_source_groups(name=...)` 仍可用。`in_archive` 表示已有群条目，`collection_enabled` 表示是否自动导入。两者相互独立。
3. 用 `search_messages` 查原话，用 `search_shares` 查文件、图片、链接和转发。指定 QQ 来源和群时，默认 `mode="auto"` 有历史消息就查归档，否则临时读本机快照。若导入落后或已经停订，传 `mode="source"` 查快照。跨群搜索只查归档，`mode="archive"` 也只查归档。
4. 临时读取默认最近 30 天，每次最多 31 天，日期包含首尾。按日浏览时可省略消息关键词。用 `get_message_context` 核对通知和后续更正。查看上下文或按要求调用 `download_attachment` 时，沿用命中的来源、群号、消息 ID、`mode` 和起止日期。保存附件还需 `attachment_id` 和可校验的本地原件。

临时查询只在内存中整理指定群的消息，不写归档、游标和订阅，不自动下载附件。快照缺失的内容无法查询。若 `stale=true`，结果来自这个 MCP 进程上次成功读取的群目录。检查 `unavailable_sources`、`get_status()` 的上游时间和导入结果，不能用忙碌或无结果判定已退群。

长期跟踪需要明确指定。用 `add_group` 启用，`remove_group` 停止后续导入并保留已有历史。范围按来源、账号和群保存，下一轮生效。移除也适用于配置名单和默认全选，重新添加即可恢复。两者都不会改变 QQ 群成员关系。

查分享用起止日期、`kind`、`query`、`sender` 或 `extension` 限定范围。查单日时，分享搜索传相同起止日。上下文保持同一 `source_id`、`group_id`、`msg_id`，用 `first_id` 或 `last_id` 作翻页游标。查看附近发言时，留意更正或补充。

补导日期含首尾，返回已写入和去重条数。QQ 来源是已可读取的本地数据，微信来源是既有上游归档，Discord 来源读取本机 Discord Desktop 缓存中的可分类消息。

独立项目 [Discord Desktop Reader](../discord_desktop_reader/README.md) 也提供自己的 MCP 入口。它使用 `discord-desktop-reader-mcp --config reader.json`，包含群列表、健康状态、消息搜索、分享搜索、上下文、增量更新和附件保存。`start_history_tracking` 可按指定帖子 ID 启动 Discord App 自动追踪，配置附件目录后默认下载附件。`history_tracking_status` 查看消息和附件进度，`stop_history_tracking` 结束会话。归档结果可用原有消息工具查询或导出。

命令行 `qq-wechat-reader --config reader.json run` 和 Windows 的 `run_reader_archive_task.py` 都调用同一个归档工作器。工作器负责同步锁、周期、去重和 `collection-status.json`，因此不会再出现两个入口各自维护一套循环的问题。

## 添加要归档的群

可以对 Codex 说「把 QQ 的某某群加入采集和归档」。先用 `discover_source_groups` 查群号和 `collection_enabled`，遇到同名群时按群号确认，再把返回的 `source_id` 和 `group_id` 传给 `add_group`。

- QQ 可以添加当前可读群目录里的群。省略了 `group_ids` 的来源默认已包含所有可读群。
- 微信可以启用已有归档来源绑定的群。每个来源绑定一个群，新群需要先配置自己的上游归档。
- Discord 可以添加本地缓存中已识别的文字频道、线程和论坛帖子。论坛帖子会作为独立群条目，回复与帖子正文保存在同一群中。
- 返回 `added` 后，运行中的定时导入会在下一轮读取新范围。重复添加返回 `already_enabled`。要立即导入现有消息，可另行调用 `update_messages`。

新增群范围保存在独立归档库，定时导入和 MCP 应使用同一配置和库。

## 启动采集和导入

- `start_collection(platform="wechat")` 启动获取微信新消息的上游计划 `QQDigest-WeChatArchive`。如需启用这个入口，在独立配置中把 `wechat_windows_task` 设为该任务名。[微信计划说明](wechat-sources.md#windows-上游采集自启)
- 独立仓库版的 `start_collection(platform="qq")` 可启动 `QQWeChatReader-QQUpstream` 计划：它复用现成的 `qq_digest.refresh.refresh_database` 刷新 QQ 可读快照，不启动 QQ Digest 应用。需要在独立配置中把 `qq_windows_task` 设为该任务名。刷新结果见独立读取器旁的 `qq-upstream-status.json`。本仓库内置的兼容版未包含 QQ 上游启动实现，调用会返回未配置。
- `start_archive_import()` 启动 `QQWeChatReader-ArchiveImport`，把已有的 QQ 本地消息和微信上游归档导入独立库。返回上一轮完成时间、导入数和群结果。上一轮记录与本次启动请求分别返回。

启动工具检查已登记任务及其启动方式，分别返回已在运行、已请求启动、未配置或不可用。Windows 接受请求后的采集和导入结果，分别看微信上游心跳与独立库的导入记录。

下载时提供包含 `attachment_id` 的原消息定位。QQ 在配置允许的 `attachment_roots` 内取原件，微信查已配置账号的本地文件目录，Discord 在配置 `attachment_cache_dir` 后从本机 Discord Desktop 缓存复制附件。缓存中没有原件时返回不可用。保存位置由 `download_dir` 控制，同名文件不会覆盖。

## 旧 QQ Digest 归档兼容

旧的 `python -m qq_digest.archive_mcp --config ...` 可显式相连，继续提供原有的六个归档查阅、补导和下载工具。它的启动工具已移除。本机默认只注册独立版本。

要把已有群聊历史带到独立库，使用 [历史复制脚本](../scripts/copy_digest_history_to_reader.py)。它用只读连接访问主库并复制到独立库，保留原消息 ID、群和已记录的发送者字段。QQ 与微信分别映射到相应来源。主库和独立库没有自动互写。
