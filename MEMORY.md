# QQ Digest 项目记忆

当前 MCP 见下方 v0.3.0 记录。先读[工作约定](AGENTS.md)和[当前架构](docs/current-state.md)，用户入口见[首页](README.md)与[文档索引](docs/README.md)。独立 Discord 归档支持 Desktop 缓存定时同步和客户端内的逐帖自动翻页。

## 2026-12-15 · 读取器 v0.3.0 与独立 MCP

- 新连接提供 14 个工具。先用 `list_accounts` 确认配置绑定的账号，再用 `search_groups` 查含未归档群的来源目录。目录读取失败时可返回本进程的最后成功结果，标记 `stale`。`get_status` 分开报告 QQ 上游与导入结果。时间来自本机状态文件和快照，不代表客户端实时登录状态。
- 指定 QQ 来源和群后，`auto` 在没有历史消息时临时读取快照。`source` 强制查快照，`archive` 只查归档。临时窗口默认 30 天，最多 31 天，复用内存 SQLite 查询消息、分享、上下文和附件定位。只在用户要求时保存可核验原件。`remove_group` 写入按来源、账号和群隔离的排除项，停订保留历史，重加解除排除。
- `qq_snapshot.py` 为按文件替换的已发布快照建立短期硬链接，正常退出清理。目录及身份缓存每轮重建。导入工作器使用独立写锁，活动日志或不支持硬链接时回退到发布锁。各数据库独立发布，不能保证它们对应同一时刻。
- 验证使用 `python -m pytest tests/test_qq_wechat_reader.py tests/test_reader_archive_mcp.py`，独立仓库 23 项通过。主项目另含 `tests/test_archive_mcp.py`、`tests/test_discord_reader.py`，合计 33 项通过。测试覆盖发布期间查询与替换、旧目录回退、群范围切换、按需核验合成附件。已用新 stdio 连接验证本机未归档 QQ 群可查消息、分享和上下文，目标群未新增持久记录。已部署独立版并重启导入工作器，完成一轮且无失败。真实附件下载、订阅变更仅用合成数据测试。已连接旧版的客户端需重新连接。

## 产品决定

- 优先保存可追溯的群消息，再考虑摘要。保留分享者、转发内作者、时间、平台、群、消息 ID 及原生定位。疑似闲聊可以折叠，仍可查找。相邻发言用于核对，不能直接认作附件说明。
- 分开处理群名片、昵称、个人备注、号码与原生标识。QQ 个人备注尚未完整接入。微信上游可能只给一个显示名。禁止按同名跨平台合并。
- 普通群、二手群分别整理。归档问答、提醒规则、话题跟踪和待办收件箱不作为当前产品入口。来源健康警示保留。私聊机器人和其他外部采集实验不属于此项目的常规归档。
- Cockpit 为统一 AI 渠道。本地查原文不依赖模型。MyCortex 自动保存按群选择，默认关闭。模型输入、备份、日志和真实配置均按私人数据处理。
- 独立读取器按需加载附件。正文读取不复制原件，附件引用和实际可用性分开判断。主应用的附件处理中另有按群读取与二手图片逻辑。Discord 附件保存本地缓存引用和 CDN 元数据，显式加载时只从 Discord Desktop 缓存复制到配置目录。
- Discord 通过 `DiscordDesktopReader` 扫描本机 Desktop 缓存。普通频道、公告频道和线程作为归档群，论坛频道中的每个帖子作为独立归档群，帖子正文和回复共享同一 `group_id`。同步仍复用 `ReaderService` 的时间窗口、60 分钟回查、消息 ID 去重和游标，不使用 Bot Token 或 Discord API。
- Discord 本地来源已接入 Chromium Block Cache 解析。`ccl_chromium_reader` 作为项目依赖安装，读取器使用 Windows 文件复制快照读取被 Discord 占用的 `data_*` 文件。每轮同步只扫描一次，下一轮显式刷新，避免按频道重复扫描。
- 当前产品按收集、归档、查阅和整理四层组织。`qq_wechat_reader.worker` 是独立归档循环的唯一实现，CLI、Windows 计划和分享包脚本都复用它。主窗口是可选的阅读和整理界面。
- 工作器默认最多等待归档锁 180 秒，超时写入 `collection-status.json` 的 `pipeline_busy` 并进入下一轮。来源刷新异常时可以从状态文件判断是来源失败还是锁占用。
- 配置群不在当前 QQ 群目录时，`ReaderService.sync_all` 返回 `group_not_in_catalog`。历史独立归档保留，排查时核对客户端当前群号和群列表。
- 2026-12-15 流程审计补齐失败定位闭环。工作器的 `collection-status.json` 现在按来源保存 `failed_groups`，包含群号、已知群名和故障码；`start_archive_import` 的上一轮导入结果会透传这份明细。缺失群不会被自动删除，仍需明确核对后再改配置。

## 开发交接

| 变更范围 | 入口和必须保留的行为 |
| --- | --- |
| 来源与导入 | `application_runner.build_collector`、`sync.run_message_sync` 和 `collector/wechat.py`。微信按群绑定并回查迟到消息。独立适配开关 `reader_module_enabled` 默认关闭，不能假定 CLI 和首次设置都走该工厂。 |
| Discord 本地来源 | `qq_wechat_reader/adapters/discord_desktop.py` 与 `qq_wechat_reader/cli.py`。按 discrawl wiretap 扫描 Chromium Cache、LevelDB 和 JSON 文件，使用频道路由确认服务器范围，消息和回复从本地缓存 JSON 提取。 |
| 独立模块 | [读取器说明](docs/qq-wechat-reader.md)。`ReaderService.read` 直读来源，`sync` 和 `UnifiedArchiveRuntime` 写独立库。微信通过 `WeChatReader` 查归档并按需读取客户端缓存。主库和独立库无自动复制。 |
| 页面与桌面 | `web/app.py`、`desktop.py`、`background_sync.py`。Windows 登录后后台更新和主窗口自启分开。首次设置期间暂停自动任务，例行更新默认间隔 10 分钟。桌面会话按配置路径隔离。 |
| 原文与查阅 | `message_collection.py`、`message_context.py` 和 `archive_mcp.py`。按同群消息 ID 核对来源。四个查询工具使用只读连接。更新与附件保存有单独的入口。维护[查阅 skill](skills/qq-digest-archive/SKILL.md)。 |
| 摘要与候选 | `manual_summary.py` 先取快照，模型等待期间允许导入，发布时校验归档、群与报告版本。`summary.py` 分段提取，`event_brief.py` 整理事件。待确认候选筛选后分页前归组，单条来源仍可独立审核。 |
| 资料与交付 | `knowledge.py` 管理本地资料，`mycortex.py` 核对引用与回执。[主项目 MIT](LICENSE) 与[独立分享版 Apache-2.0](share/LICENSE) 分开维护，分享说明通过 `scripts/build_reader_share.py` 复制。 |

### 早期 MCP 查分享、补导和下载记录（当前以 v0.3.0 为准）

- `search_shares` 按群、日期、外层发送者、类型和文件扩展名筛选原消息。文件名和链接可来自归档元数据或转发。转发保留内层作者及能核对的时间。返回附近原话与同群消息 ID。微信补导复用已有卡片附件元数据解析，补齐老记录时仍沿用归档的去重和校验逻辑。
- `update_messages` 只处理已启用的指定群。复用 `group_batch.collect_batch` 和存储活动锁，从已有的可读 QQ 来源或绑定的微信上游归档补导。导入不推进自动同步游标，分别返回最新消息时间和上游状态。下载和识图不在更新过程中运行。
- `download_attachment` 按群、消息 ID 和附件选择器重新核对来源。仅取已允许目录和 QQ 已缓存的可校验原件，成功后再生成最终文件，避免覆盖同名文件。额外目录通过启动参数配置。原件缺失、校验失败或只有远程线索时无下载结果。用法与保存目录见[MCP 指南](docs/archive-mcp.md)。
- 本机 MCP 注册已增加当前微信上游配置所指的附件文件夹。已同步本机 skill。新进程用当前注册参数发现六个工具，并只读打开了当前归档。补导和下载通过合成来源验证。
- 现行入口为 `qq_wechat_reader.archive_mcp --config <reader.json>`。默认 Codex 注册名沿用 `qq-digest`，14 个工具支持独立归档及 QQ 快照查询，保留发送者与原文定位。群用来源和字符串群 ID 定位。旧 MCP 保留六个兼容工具，已删除调用桌面同步进程的启动代码。
- 2026-12-15 拆开启动入口。`start_collection(platform)` 只检查或启动指定平台的上游。微信用现有 `QQDigest-WeChatArchive` 计划，QQ 上游返回未配置。`start_archive_import()` 检查或启动独立的 `QQWeChatReader-ArchiveImport`，并返回上一轮完成的导入记录。两个入口核对各自的 Windows 任务操作，计划已运行时返回状态。
- 本轮使用 Codex 和 DSH 各自的本机配置发现八个工具。实际调用确认微信采集和归档导入均返回已运行，QQ 上游返回未配置。用合成计划覆盖两个任务的独立启动分支，未停止正在运行的任务。旧项目专项 24 项、独立仓库 13 项通过，入口回归为 `tests/test_reader_archive_mcp.py`。
- 独立计划用当前用户登录触发和无窗口 Python 运行。软件初始部署已从旧主库只读复制全部 24 个已登记群的历史。现有上游与桌面主库保持独立，旧报告沿用旧库。QQ 依赖可读快照持续更新，微信依赖其上游归档任务。独立调度按来源和群报告失败，某个群读不到仍继续处理其他群。
- 前次独立部署验证覆盖任务登记与实跑、Codex 和 DSH 的新 stdio 注册、对两个平台查真实归档及触发独立任务。部署时的导入确认 21 个 QQ 群与 1 个微信群可读，另一个 QQ 群没有出现在当时的快照。未注销验证登录触发。前次旧项目专项 88 项通过，独立仓库 13 项通过。
- 2026-12-24 独立 QQ 上游接通：新增 `QQWeChatReader-QQUpstream` Windows 当前用户计划（登录触发、失败重试、IgnoreNew），运行 `D:\Apps\QQWeChatReader\run_qq_upstream_task.py --config D:\Dev\QQWeChatReader\data\reader.json`；`qq_upstream.py` 复用现有 `qq_digest.refresh.refresh_database` 刷新 QQ 可读快照，不启动 QQ Digest 应用。独立配置新增 `qq_windows_task` 与 `qq_upstream_interval_seconds=120`，读取器 `interval_seconds=60`。`start_collection(platform="qq")` 已改为核对并启动该计划（独立仓库 f9c7a85，16 项通过）。已停止 QQDigestDesktop --background-sync 并删除 `QQDigestMessageSync` 自启。实测独立刷新后归档新增到 20:26 的 QQ 消息并经 MCP list_groups/search_messages 查到；停计划后调用 `start_collection` 返回 requested 并恢复。遗留：每轮刷新 `nt_msg.db` 报解密/完整性校验失败（读取仍走 FTS），`qq-upstream-snapshots` 的锁定 sidecar 会累积。
- 2026-12-24 追查 `nt_msg.db`：解密可读约 192 万行，但 `quick_check`/全表扫描报 malformed（页 262145 重复引用、262144 未使用、3 个索引条目数不符），旧 8 月快照同样有这些错误；REINDEX、丢弃坏索引、VACUUM 都失败，属 QQ 原始库的结构问题，未改原始库。同日发现读取器 60 秒周期与上游发布 `os.replace` 相撞会 PermissionError；已用 `pipeline_lock.py` 的 `collection.lock` 串行两者（独立仓库 043d329，17 项通过），加锁后连续刷新成功、读取器随后立即导入。
- 2026-12-24 更正上一行“原始库结构问题”的判断：这是 NTQQ 的 1024 字节私有头让 SQLite 的 1 GiB 锁页（`PENDING_BYTE`）错位一页导致的 quick_check 误报（NTQQ 保留页是 262144，标准 SQLite 当 262145），不是数据损坏或 schema 变化。[QQBackup 讨论 #92](https://github.com/orgs/QQBackup/discussions/92)。独立仓库 `ntqq_sqlite.py` 在上游刷新期间用 `sqlite3_test_control(SQLITE_TESTCTRL_PENDING_BYTE, 0x40000000-1024)` 修正并还原（独立仓库 b6243fd）；实测 19 个数据库全部成功、`files_failed=0`，`nt_msg.db` 新快照已发布，读取器默认 pending byte 的 `_scan_metadata` 也能读取。
- 本轮相关回归 209 项通过，覆盖 MCP、消息和上下文、两平台读取、批量与定时同步、来源状态和二手信息。最后一轮 `python -m pytest tests/test_archive_mcp.py tests/test_message_collection.py tests/test_wechat_collector.py` 共 32 项通过，覆盖跨月附件目录、最近导入时间、图片原件和目录限制。两批有重叠。
- 本轮全量在末轮调整前启动，1959 项通过、4 项跳过、2 项失败。失败仍为下文记录的两项首次设置合成样本测试，预期 1 条、实际 0 条。最终版本已复跑受末轮调整影响的专项。新 MCP 注册和分享查询已用现有归档只读核对，未向真实归档写入消息或保存真实附件。

### 先前文档校准

重写当前使用说明、运行指南、来源排查、MCP、独立模块、分享版模板和四份 AI 说明。用[索引](docs/README.md)区分当前文档和历史记录。旧的本机安装路径、进程快照、真实群标识和相邻项目实验不再作为交接依据。按日期归档的设计、评审和验收保留原文。历史版本可由 Git 追溯。

### MCP 添加归档群与统一工作器（v0.2.3）

- `discover_source_groups` 列出 QQ 可读群目录和已有绑定的微信来源，返回当前是否纳入自动归档。`add_group` 只接受明确的来源和群标识。QQ 范围可以添加当前可读群，微信新增群需先单独配置上游归档。
- `reader_group_enrollments` 按来源、账号、群保存额外范围。`ReaderService` 每轮重新读取，与配置中的 `group_ids` 合并，重复添加幂等。未提供 `group_ids` 的来源仍按默认全选处理。新增设置只影响独立归档，不写入桌面主库。
- 本次旧项目 `python -m pytest tests/test_reader_archive_mcp.py tests/test_qq_wechat_reader.py tests/test_archive_mcp.py tests/test_application_runner.py` 25 项通过，独立仓库读取器与 MCP 专项 14 项通过。合成来源覆盖查群、重复添加和已有导入进程下一轮纳入新群。本机用 Codex 注册启动新 MCP 进程，已发现十个工具并只读验证两平台群目录。真实群范围未写入。
- 本次整理把命令行、Windows 计划和分享包脚本收口到 `qq_wechat_reader.worker`，并让每轮统一使用 `collection.lock` 和 `collection-status.json`。新增工作器专项测试后，`tests/test_qq_wechat_reader.py tests/test_reader_archive_mcp.py tests/test_cli.py` 共 24 项通过。

## 2026-12-29 Discord 读取器更新

- 已实现 `qq_wechat_reader.adapters.discord_desktop.DiscordDesktopReader` 和 `DiscordDesktopSourceConfig`。读取本机 Discord Desktop 缓存中的频道元数据、帖子消息和回复，论坛帖子作为独立归档群。
- 已支持本地 Chromium 缓存附件引用和显式复制。附件 URL、文件名、大小、MIME 类型保存在消息元数据中，配置 `attachment_cache_dir` 后由 `load_attachment` 或 MCP 下载工具复制缓存原件。
- `tests/test_discord_reader.py tests/test_qq_wechat_reader.py tests/test_reader_archive_mcp.py tests/test_archive_mcp.py` 共 29 项通过。测试覆盖论坛帖子发现、正文、回复、Chromium 简单缓存、gzip JSON、附件复制、SQLite 去重和游标推进。真实 Discord 缓存扫描已做只读探测，缓存内容本身可能不完整。
- 2026-12-29 用当前 Windows Discord Desktop 目录做只读探测，`full_cache=true` 扫描 886 个候选文件，识别 444 个频道元数据、22 个消息群和 22 条消息。默认路由筛选模式未发现消息，当前客户端缓存需要 `full_cache=true` 才能覆盖这些记录。
- Discord Desktop 来源只能归档客户端已经缓存的消息。需要更多论坛历史时，先在客户端打开并滚动目标帖子，再用 `run --once` 或较短间隔的 `run` 增量导入。不能把本地缓存数量当成服务器完整历史。
- 2026-12-29 接入 Chromium Block Cache 后，用当前 Windows Discord Desktop 目录只读验证到 2486 条消息、154 个以上可读群条目，最新消息时间到 2026-12-29 07:17 UTC。通过独立归档入口同步验证写入 2486 条消息，161 个群同步结果全部成功。测试和验证均未使用 Bot Token 或 Discord API。
- 2026-12-29 新增独立项目 `discord_desktop_reader/`。它复制 Discord Desktop 适配器、模型、SQLite Store、CLI 和轮询工作器，不依赖 QQ/微信读取器。独立项目专项测试 4 项通过，`health` 和 `sync --days 3650` 已用当前 Windows Discord Desktop 目录验证，归档写入 2486 条消息。

## 2026-12-30 Discord 自动归档与留存

- 独立读取器使用 `run --once` 作为 Windows 计划任务入口。按当前用户交互式登录运行，登录时触发，每 5 分钟增量同步一次，任务自身禁止重入。每轮结果写到数据库旁的 `collection-status.json`。已在 Windows 上验证定时触发、成功退出、SQLite 入库及本地附件复制。
- 同步保留 SQLite 中已写入的正文、回复和频道资料。配置 `attachment_cache_dir` 后，同步从 Chromium 缓存复制可匹配的完整附件，MCP 优先读取归档副本。源内容在首次捕获前已从本地缓存消失时，无法恢复。
- `python -m pytest -q` 在独立项目目录下通过 6 项测试。留存测试模拟论坛帖、回复和带签名的块缓存附件，移除上游缓存后再用 MCP 读取上下文和下载归档文件。

## 2026-12-30 内置 Discord App 历史追踪

- 独立读取器内置 DHT v47.5 的 MIT 授权追踪模块和对应第三方声明，使用现有 SQLite 和消息模型。移除了外部 DHT 数据库导入配置。日常定时扫描仍从 Discord Desktop 缓存读取。
- `track --group-id` 或 MCP `start_history_tracking` 指定帖子后，通过临时回环连接启动 Discord App、打开目标、载入追踪模块并滚动历史。结束后恢复普通客户端。可用 `through_known` 跨过旧归档，或用 `manual` 选择手动启动。每次只写入目标频道，以 Discord 原生消息 ID 去重。
- 追踪会话默认后台下载 Discord 附件记录中指向官方 CDN 的原件，检查实际字节数再写到现有附件归档目录。可从 CLI 或 MCP 关闭主动下载。定时任务继续复制本地缓存中的附件。
- 在接入图片副本前，独立项目 9 项测试通过。Windows Discord App 真机已验证自动打开、自动翻页、SQLite 入库和到帖首结束，并通过 MCP 导出了已保存的附件。

## 2026-12-30 Discord 图片附件副本

- 追踪时尽早下载附件。字节数与记录不同但通过 Pillow 完整解码的 PNG、WebP、JPEG 和 GIF 存为图片副本；定时扫描和按需导出会从桌面缓存尝试同一附件的图片副本。原件目录继续校验原始字节数，副本另存并使用真实格式。MCP 导出标记 `variant=usable_copy`。
- 独立项目 `python -m pytest -q` 通过 11 项测试。新增测试覆盖 CDN 图片副本、已归档原件的导出优先级和桌面缓存降级。用前次实机归档记录验证了 CDN 和桌面缓存均可补存图片副本，并通过 MCP 测试了补存文件的导出标记和字节一致性。源链接失效且客户端缓存中没有可用文件时仍只能保留引用。

## 2026-12-31 Discord 连续追踪清理

- Discord App 在同一渲染器内切帖时会保留上一轮追踪对象。新的注入会先执行上一轮卸载，停止消息监听、自动翻页和等待请求，并移除旧控制面板。关闭面板和自动追踪结束共用卸载入口。旧版面板存在时沿用其关闭按钮。
- 定时缓存扫描可能只有帖子的消息，缺少论坛归属、频道类型和原帖标题。更新目录时保留已知的论坛归属和类型，并保留原名直到出现新的有效标题。此次用本地目录记录补回受影响的归属。
- 本轮在独立项目目录运行 `python -m pytest -q`，13 项通过。新增回归覆盖目录元数据留存，以及同一渲染器内替换追踪时无弹窗，卸载后清理监听、定时器和面板。完整 Discord App 的连续注入验证待补。

## 先前文档校准的验证记录

以下为本轮针对源码的检查，不涉及真实账号、Windows 登录自启或重新发布安装包。

- 在项目根目录运行下面的专项测试，183 项通过。覆盖独立读取器、两平台采集、主程序同步、后台更新、来源状态、归档 MCP、消息上下文、配置、摘要与候选。
- 另行复跑 `tests/test_first_use.py::test_selection_import_resume_dedup_and_zero_messages` 和 `tests/test_first_use_web.py::test_complete_flow_without_ai_then_reopen`，原样均失败，预期 1 条、实际 0 条。两者共享的合成全文索引记录中 `40021` 与 `40027` 群字段不一致，`NTQQCollector._collect_searchable` 要求二者都匹配。只在临时数据库中对齐这两个字段后，两项测试函数均通过。未改仓库测试或生产查询条件，不能据此判断真实用户导入异常。
- 用合成 SQLite 来源验证独立 CLI 的 `health`、`discover`、`read`、`sync`、`run --once` 和文档 Python 示例。用配置模型校验微信 YAML 和摘要 JSON，用 Typer 检查四条主 CLI 命令参数。用隔离配置启动 Web，登录页返回 HTTP 200。
- 检查本次 17 份文档的 112 处相对链接、示例格式以及常见个人路径、身份标识与凭据模式。检查范围限本次交付文件，未清理 Git 历史。
- 没有运行全量测试。历史验收中微信真实图片指纹未匹配，合成图片测试无法替代实机验收。后续见[维护重点](docs/ROADMAP.md)。

```powershell
python -m pytest tests/test_qq_wechat_reader.py tests/test_application_runner.py tests/test_ntqq_collector.py tests/test_wechat_collector.py tests/test_sync.py tests/test_archive_mcp.py tests/test_message_collection.py tests/test_message_context.py tests/test_source_health.py tests/test_background_sync.py tests/test_config.py tests/test_summary.py tests/test_summary_chunking.py tests/test_candidates.py tests/test_candidate_context.py
```

## 运行与故障定位

- 先核对实际启动配置与存储目录，再查群、来源、最新消息和最后同步。桌面登记可随版本切换，文档不固定个人路径或宣称后台正在运行。
- 微信需要独立上游。先查心跳再查导入，补导只读上游已有记录。[来源排查](docs/source-health.md)列出处理步骤。
- 2026-12-15 微信上游改由当前用户的 Windows 任务计划程序启动。任务现在使用 `pythonw.exe` 在同一个无终端进程中运行采集器，保留退出码。登录后延迟 30 秒，失败重试配置为每分钟一次、最多五次，同时每三分钟检查是否需要启动，禁止任务多开。更换 Windows 用户或采集器安装路径后要检查任务参数。[自启说明](docs/wechat-sources.md#windows-上游采集自启)
- 本轮用合成采集器核对窗口为空且能返回指定失败码。真实任务已切换，旧终端消失，新采集进程无控制台并恢复心跳。周期重拉在前一轮用临时合成任务验证，未实际注销验证登录触发。
- 变更接口、部署或 AI 渠道后同步更新对应指南和本文件。持续保留验证范围和未解决的问题，避免把历史测试写成本次执行结果。
