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

## 在 Discord App 自动向上补录

读取器内置 [Discord History Tracker 的开源追踪模块](https://github.com/chylex/Discord-History-Tracker/tree/v47.5/app/Resources/Tracker)。追踪在已打开的 Discord 桌面客户端中读取已加载的消息、滚动加载更早的消息，并通过本机回环连接直接写入现有 SQLite。

Windows 自动追踪需要安装 `tracking` 依赖组，可以用 `python -m pip install -e ".[tracking]"`。指定帖子 ID 后，项目用临时回环连接启动 Discord App、打开指定帖、运行内置追踪模块，结束后恢复普通客户端。若 Discord 已运行，使用 `--restart-discord` 允许重启。

```powershell
discord-desktop-reader --config reader.json track --group-id <帖子ID> --restart-discord --through-known
```

尚未归档的帖子需要额外传入 `--guild-id <服务器ID>`。也可调用 MCP 的 `start_history_tracking`，传入对应的 `group_id`、`guild_id`、`restart_discord` 和 `through_known`。默认到达帖首或读到一页已归档的消息时结束。启用 `through_known` 后会穿过已有历史，直到帖首或达到单轮 10 分钟时限。本轮状态和新增条数可用 `history_tracking_status` 查看，可用 `stop_history_tracking` 提前结束。CLI 可用 `Ctrl+C` 停止。

追踪保存正文、回复关系、发送者和附件引用。配置 `attachment_cache_dir` 后，追踪默认在翻页时从 Discord CDN 下载附件，尽量在链接有效时留存。字节数匹配的文件按原件归档。尺寸或编码不同而仍能完整解码的 PNG、WebP、JPEG 和 GIF 保存为可用副本。定时扫描和按需导出也会检查桌面缓存中同一附件的可用图片。CLI 的 `--no-download-attachments` 和 MCP 的 `download_attachments=false` 可以跳过追踪时的主动下载。

追踪状态包含待下载、已保存、可用副本和失败数量。MCP 导出优先使用已归档的原件。导出的图片副本使用实际格式的扩展名，文件名带「副本」，结果包含 `variant=usable_copy`。下载不完整或无法解码的响应会跳过。

同一个 Discord 窗口可连续追踪多个帖子。加载下一轮时自动卸载上一轮的监听、定时器和请求。停止追踪或关闭追踪面板时同样会清理。

需要在已打开的客户端中手动启动时，使用 `track --manual` 或 MCP 的 `manual=true`，再在目标帖子的控制台运行已复制的模块。

## 数据范围

定时缓存扫描可归档已落盘的数据。启用客户端追踪后，也可直接归档目标帖子中由客户端加载的消息。

源帖被删除或缓存被轮换后，SQLite 保留已经归档的正文和回复，附件目录保留已复制的文件。若源内容在首次同步前已从本地缓存消失，读取器无法恢复它。

普通频道、公告频道、线程和论坛帖子会作为归档群。论坛帖子正文和回复共享同一个 `group_id`。查询和导出可以直接读取 `reader.sqlite`。

缓存里暂时缺少线程资料时，目录仍保留已知的帖子名称、所属论坛和频道类型。

## MCP

安装项目后，可以把独立 MCP 入口注册给 Codex：

```powershell
codex mcp add discord-desktop-reader -- python -m discord_desktop_reader.mcp --config (Resolve-Path reader.json)
```

MCP 提供群列表、来源健康、消息搜索、分享搜索、消息上下文、增量更新和附件保存。附件导出优先从已保存的本地副本读取，包括客户端追踪下载和缓存归档得到的文件。
