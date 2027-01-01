# 当前架构

更新于 2026-12-15。项目按收集、归档、查阅和整理四层运行。

## 数据流

```text
QQ 可读数据目录 ─── QQReader ───────┐
                                    │
微信上游 SQLite ─── WeChatReader ───┼─ ReaderService ── MessageStore
Discord Desktop 缓存 ─ DiscordDesktopReader ─┘                │
                                    │                         │
                                    │                         ├─ MCP
                                    │                         ├─ CLI / 其他程序
                                    │                         └─ 定时归档工作器
                                    │
reader.sqlite ──────────────────────┴─ QQ Digest 阅读和整理界面
```

### 来源层

QQ 来源是已经可以读取的本地 NTQQ 数据目录。微信来源是上游采集器写出的 SQLite 归档。Discord 来源是本机 Discord Desktop 缓存，读取器只扫描本地文件，不提取 Token，也不调用 Discord API。来源适配器只负责读取平台数据，并保留原生定位。

`DiscordDesktopReader` 按 discrawl wiretap 的路径扫描 Discord Desktop 的 Chromium Block Cache、Simple Cache、LevelDB 和 JSON 文件，提取能确认频道路由的消息 JSON。文字频道、公告频道、线程和论坛帖子映射为归档群，帖子正文和回复保留在同一组消息中。每轮同步只扫描一次，下一轮开始时显式刷新，消息归档复用 `ReaderService` 的时间窗口、60 分钟回查、消息 ID 去重和游标。附件只从本地 Chromium 缓存复制，读取器不通过 CDN 补下载。

读取器不会从没有来源记录的地方补出消息。来源停更时，归档里的历史记录仍然可查。

### 归档层

`ReaderService` 负责群发现、范围核对、增量同步、游标和失败隔离。`MessageStore` 把消息、发送者字段、附件元数据、群和同步记录写入独立的 `reader.sqlite`。

每条消息保留平台、账号、群、群名、消息 ID、时间、发送者、消息类型、原文、附件引用和来源定位。群名片、昵称、个人备注、QQ 号和平台原生标识分开保存。

`reader_group_enrollments` 保存通过 MCP 加入的群范围。它和配置里的 `group_ids` 合并，重复添加不会产生重复设置。QQ 群需要出现在当前可读群目录。微信每个来源绑定一个群，新微信群需要先配置自己的上游归档。

### 查阅层

`qq_wechat_reader.archive_mcp` 是当前 MCP 入口。历史查询只读独立归档。指定 QQ 群时还可直接读取已发布快照，在内存中查消息和分享，不写入长期归档。更新、下载和群范围设置是单独的操作。

MCP 提供账号和状态查询、来源群发现、原话、分享、前后文、按群补导、附件保存、增删归档范围与计划启动。`reader_group_exclusions` 记录停订范围，优先于配置名单和默认全选。重加群时撤销对应排除项。详见 [MCP 指南](archive-mcp.md)。

附件只保存元数据和本地引用。`load_attachment` 或 MCP 下载操作被明确调用时，读取器才载入或复制原件。原件被清理、指纹未匹配或图片密钥不可用时，消息仍然保留，附件状态单独返回。

### 工作器层

`qq_wechat_reader.worker` 是唯一的独立归档循环入口。命令行 `qq-wechat-reader ... run`、Windows 脚本和分享包脚本都调用它。

每轮工作器会在有限时间内获取 `collection.lock`，读取来源，写入 `reader.sqlite`，再用原子替换更新 `collection-status.json`。QQ 来源刷新和归档导入共用同一把锁，避免 Windows 上读取快照时发生替换冲突。锁长时间被来源占用时，工作器记录 `pipeline_busy` 并进入下一轮，不会永久卡住。

Windows 登录后可启动 `QQWeChatReader-ArchiveImport`。主窗口 `QQDigestDesktop` 属于可选的阅读和整理界面，不是消息更新的必要进程。

## QQ Digest 界面

`qq_digest` 保留阅读和整理用途，包括原始消息核对、摘要、收藏、资料候选和 MyCortex 保存。旧主库和独立 `reader.sqlite` 是两份物理存储，项目不会在没有明确导入动作时自动互写。

归档问答、摘要问答、提醒规则、话题跟踪、待办收件箱和自动发送已经从当前产品入口移除。旧数据库表和兼容代码保留，用于打开历史归档和完成迁移。

## 代码入口

| 用途 | 入口 |
| --- | --- |
| 统一读取与归档 | `qq_wechat_reader/service.py` |
| QQ 适配器 | `qq_wechat_reader/adapters/qq.py` |
| 微信适配器 | `qq_wechat_reader/adapters/wechat.py` 与 `qq_wechat_reader/wechat_reader.py` |
| Discord 本地适配器 | `qq_wechat_reader/adapters/discord_desktop.py` |
| 独立 Discord Desktop 项目 | `discord_desktop_reader/`，包含独立 CLI、SQLite Store 和轮询工作器 |
| 独立归档循环 | `qq_wechat_reader/worker.py` |
| 命令行 | `qq_wechat_reader/cli.py` |
| MCP | `qq_wechat_reader/archive_mcp.py` |
| 原始消息界面 | `qq_digest/web/app.py`、`qq_digest/message_collection.py` |
| 摘要与资料整理 | `qq_digest/manual_summary.py`、`qq_digest/candidates.py`、`qq_digest/knowledge_library.py` |

## 运行边界

- 主窗口可以关闭，独立归档工作器仍可运行。
- AI 只处理已经选定的归档内容，不能读取未采集的消息。
- 网络请求只用于已配置的头像服务或用户明确要求的外部能力。消息原文、数据库和附件按本机私人数据处理。
- 历史设计、审计和验收文档保留在 `docs/superpowers` 和按日期命名的文档中，它们只描述当时状态。
