# Discord Desktop Reader

独立读取本机 Discord Desktop 缓存的归档工具。它不需要 Bot Token，也不调用 Discord API。采集路径按 [discrawl wiretap](https://github.com/openclaw/discrawl/tree/main/internal/discorddesktop) 的核心方式实现，使用 Chromium Block Cache、Simple Cache、LevelDB 路由状态和 JSON 响应。

## 安装

```powershell
python -m pip install -e .
Copy-Item reader.example.json reader.json
```

`ccl_chromium_reader` 用于解析 Chromium Block Cache。缓存原目录被 Discord 占用时，读取器会复制到 `snapshot_cache_dir` 后解析。

## 使用

```powershell
discord-desktop-reader --config reader.json health
discord-desktop-reader --config reader.json discover
discord-desktop-reader --config reader.json sync --days 3650
discord-desktop-reader --config reader.json run --interval 30
```

`run` 会定期扫描本地缓存，把新增帖子、回复和附件元数据写入独立 SQLite。设置 `attachment_cache_dir` 后，每轮同步也会把能匹配到的完整本地附件复制到该目录。MCP 下载附件时优先使用已归档的文件。

在 Windows 任务计划程序中，可以设置为当前用户登录时启动，并每 5 分钟用 `pythonw.exe -m discord_desktop_reader.cli --config <绝对配置路径> run --once` 执行一次。工作目录设为独立项目目录，任务运行时跳过重复启动。每轮结果写入数据库旁的 `collection-status.json`。

## 用 DHT 补录历史

将 `dht_database` 设为已有 [Discord History Tracker](https://dht.chylex.com/) `.dht` 数据库的绝对路径。目前支持 DHT v47.5 使用的 schema 11。打开要补录的论坛帖子后，在 DHT 追踪脚本中点 `Start Tracking`。DHT 默认向上翻页，遇到已保存的消息时暂停。论坛帖子按需要逐个打开。

定时归档、CLI `sync` 和 MCP `update_messages` 会只读导入 DHT 已保存的消息。两个来源用同一频道 ID 和消息 ID 去重，DHT 可补入早于桌面缓存游标的历史。DHT 已下载且大小与附件原件匹配的文件会复制到 `attachment_cache_dir`，支持 `.dht` 内存储和配套的 `.dht_downloads` 文件。每轮结果在 `collection-status.json` 的 `input` 为 `dht` 的条目中查看。

## 数据范围

读取器只能归档已经落盘到 Discord Desktop 缓存的内容。客户端进程内存中尚未写入缓存的消息，需要等 Discord 生成缓存文件后才能被下一轮扫描发现。

源帖被删除或缓存被轮换后，SQLite 保留已经归档的正文和回复，附件目录保留已复制的文件。若源内容在首次同步前已从本地缓存消失，读取器无法恢复它。

普通频道、公告频道、线程和论坛帖子会作为归档群。论坛帖子正文和回复共享同一个 `group_id`。查询和导出可以直接读取 `reader.sqlite`。

## MCP

安装项目后，可以把独立 MCP 入口注册给 Codex：

```powershell
codex mcp add discord-desktop-reader -- python -m discord_desktop_reader.mcp --config (Resolve-Path reader.json)
```

MCP 提供群列表、来源健康、消息搜索、分享搜索、消息上下文、增量更新和附件保存。附件可以来自 Discord Desktop 本地缓存或 DHT 已下载的本地副本。
