# QQ Digest

QQ Digest 现在由四个边界清楚的部分组成。

```text
QQ 可读来源 ─────┐
                 ├─ qq_wechat_reader ── reader.sqlite ── MCP / 其他程序
微信上游归档 ────┘          │
                            └─ 原始消息、来源、发送者、群、附件元数据

reader.sqlite ────────────── QQ Digest 可选界面 ── 阅读、摘要、收藏、资料整理
```

独立读取器负责收集已有可读来源、写入统一归档和提供查询接口。QQ Digest 界面负责阅读和整理。两者可以分别运行，独立归档不会自动改写旧主库。

## 日常使用

### 只收集和查消息

使用独立读取器的 [配置示例](share/reader.example.json)，然后运行一次导入。

```powershell
python -m pip install -e ".[mcp]"
qq-wechat-reader --config reader.json run --once
```

长期运行使用同一个入口。

```powershell
qq-wechat-reader --config reader.json run --interval 600
```

Windows 计划任务使用 [归档工作器](scripts/run_reader_archive_task.py)。它和命令行使用同一套同步、锁和状态记录逻辑。MCP 的 `start_archive_import` 只管理这个归档导入计划。

### 在 Codex 里查归档

```powershell
codex mcp add qq-digest -- python -m qq_wechat_reader.archive_mcp --config (Resolve-Path reader.json)
```

先用 `list_accounts` 核对账号，`search_groups` 搜索来源目录。未加入归档的 QQ 群可以临时查本机快照中的原话、前后文、链接、图片和文件。普通查询不会订阅群或保存附件。`get_status` 区分上游刷新和归档导入，`remove_group` 停止后续导入并保留历史。

添加群时先调用 `discover_source_groups` 确认平台、群名、群号和来源，再调用 `add_group`。QQ 群需要出现在可读群目录中。微信新群需要先有自己的上游归档来源。

### 使用 QQ Digest 界面

```powershell
qq-digest serve --config config/config.yaml
```

界面用于阅读原始消息、查看上下文、生成摘要、收藏重点和整理资料。摘要是阅读层，原始消息和来源定位始终保留。主窗口可以不设置开机自启，消息更新由独立归档工作器负责。

## 当前保留的能力

- QQ、微信和 Discord 统一消息模型，保留平台、账号、群、群名、发送者字段和原生来源定位
- Discord Desktop 本地缓存中的论坛帖子、回复和附件引用的增量归档
- 原始消息、发送者、链接、图片、文件和转发元数据归档
- 群名、群号、群名片、昵称、个人备注和 QQ 号分开保存
- 消息按群和时间查询，支持同群前后文核对
- 附件按需加载，查询消息时不复制图片和文件
- 定时归档、去重、游标、来源健康状态和失败隔离
- MCP 查阅、补导、下载和群范围管理
- 可选摘要、收藏、资料候选和 MyCortex 保存

## 当前不作为产品入口的能力

归档问答、摘要问答、提醒规则、话题跟踪、待办收件箱和自动发送不属于当前主流程。旧数据库仍保留兼容表，旧归档可以继续打开。独立读取器也不负责登录 QQ 或微信，不扫描客户端进程，不凭空生成未采集的消息。

## 文档入口

- [当前架构](docs/current-state.md)
- [文档索引](docs/README.md)
- [MCP 指南](docs/archive-mcp.md)
- [独立读取器](docs/qq-wechat-reader.md)
- [独立 Discord Desktop 读取器](discord_desktop_reader/README.md)
- [来源排查](docs/source-health.md)
- [维护重点](docs/ROADMAP.md)
- [项目记忆](MEMORY.md)

主项目使用 [MIT](LICENSE)。独立读取器分享包使用 [Apache-2.0](share/LICENSE)。
