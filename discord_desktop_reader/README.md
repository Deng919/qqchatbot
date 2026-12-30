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

1. 运行 `discord-desktop-reader --config reader.json track`，或调用 MCP 的 `start_history_tracking`。脚本会复制到剪贴板。可用 `--group-id` 或 MCP 的 `group_id` 锁定指定帖子。
2. 在 Discord App 完整打开目标帖子，用 `Ctrl+Shift+I` 打开开发者工具，在 `Console` 粘贴脚本并按回车，追踪会立即开始。客户端关闭快捷键时，可在启动追踪时加入 `--enable-console` 或传入 `enable_console=true`，然后重启 Discord。
3. 默认到达帖首或发现已归档的一页时暂停。需要穿过已有历史时，在面板的 `Settings` 中把遇到已归档消息的行为设为 `Continue Tracking`。

追踪直接存下正文、回复关系、发送者和附件引用。能匹配的本地附件文件由现有缓存归档流程留存。切换帖子时关闭当前接收器并启动新会话。CLI 可以用 `Ctrl+C` 关闭接收器，MCP 可以调用 `history_tracking_status` 和 `stop_history_tracking`。

## 数据范围

定时缓存扫描可归档已落盘的数据。启用客户端追踪后，也可直接归档目标帖子中由客户端加载的消息。

源帖被删除或缓存被轮换后，SQLite 保留已经归档的正文和回复，附件目录保留已复制的文件。若源内容在首次同步前已从本地缓存消失，读取器无法恢复它。

普通频道、公告频道、线程和论坛帖子会作为归档群。论坛帖子正文和回复共享同一个 `group_id`。查询和导出可以直接读取 `reader.sqlite`。

## MCP

安装项目后，可以把独立 MCP 入口注册给 Codex：

```powershell
codex mcp add discord-desktop-reader -- python -m discord_desktop_reader.mcp --config (Resolve-Path reader.json)
```

MCP 提供群列表、来源健康、消息搜索、分享搜索、消息上下文、增量更新和附件保存。附件保存只复制 Discord Desktop 已经缓存到本机的原件。
