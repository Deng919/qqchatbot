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

`run` 会定期扫描本地缓存，把新增帖子、回复和附件元数据写入独立 SQLite。附件原件只从本地缓存复制到 `attachment_cache_dir`。

## 数据范围

读取器只能归档已经落盘到 Discord Desktop 缓存的内容。客户端进程内存中尚未写入缓存的消息，需要等 Discord 生成缓存文件后才能被下一轮扫描发现。

普通频道、公告频道、线程和论坛帖子会作为归档群。论坛帖子正文和回复共享同一个 `group_id`。查询和导出可以直接读取 `reader.sqlite`。

## MCP

安装项目后，可以把独立 MCP 入口注册给 Codex：

```powershell
codex mcp add discord-desktop-reader -- python -m discord_desktop_reader.mcp --config (Resolve-Path reader.json)
```

MCP 提供群列表、来源健康、消息搜索、分享搜索、消息上下文、增量更新和附件保存。附件保存只复制 Discord Desktop 已经缓存到本机的原件。
