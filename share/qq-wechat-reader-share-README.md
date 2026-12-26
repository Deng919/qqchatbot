# QQ / WeChat Reader

维护者 [Deng919](https://github.com/Deng919) · [独立仓库](https://github.com/Deng919/qq-wechat-reader) · [Apache-2.0](LICENSE) · [署名与声明](NOTICE)

这是供其他程序调用的 Python 3.11+ 消息读取模块。可以按群和时间读原话，也可以定时把来源中的消息写入独立 SQLite 库。无需运行 QQ Digest。

## 先准备自己的来源

- QQ 使用已可读的 NTQQ 数据目录和对应账号标识。
- 微信使用兼容的上游群聊归档。一个来源项对应一个微信群。上游采集器需要另行运行。
- 只用一个平台时删除另一项。仅查微信原文时可以省略 `account_dir`、`attachment_cache_dir` 和 `wxid`。需要本地附件时再填写对应目录。

此包提供独立导入和查阅。Windows 定时任务由使用者选择是否登记。客户端登录、微信上游采集及 AI 摘要由其他程序负责。附件仅从已有本机文件中按需保存。

## 试读

在独立仓库或解压后的分享包根目录运行以下命令。

```powershell
python -m pip install .
if (-not (Test-Path reader.json)) { Copy-Item reader.example.json reader.json }
```

编辑 `reader.json`，替换[示例配置](reader.example.json)中的标识和路径。先检查来源和群，再读一段已知有消息的时间。以下微信 ID 与示例一致，日期按需调整。

```powershell
qq-wechat-reader --config reader.json health
qq-wechat-reader --config reader.json discover
qq-wechat-reader --config reader.json read --source-id wechat-local --group-id wechat-group-1 --start 2026-12-01T00:00:00+08:00 --end 2026-12-01T23:59:59+08:00
```

`read` 直接读取来源，输出每行一个 JSON 对象。加 `--archived` 读取独立归档。QQ 默认来源 ID 是 `qq:账号标识`，也可设置 `source_id`。请勿公开真实配置、原始输出、数据库和附件。

## 定时同步

设置 `store_path` 指向单独的可写库。QQ 来源可通过 `group_ids` 限定自动导入范围。如果只需一个群，也可以使用上面的 `read` 或 `ReaderService.sync(source_id, group_id)`。

```powershell
qq-wechat-reader --config reader.json run --once
qq-wechat-reader --config reader.json run --interval 600
```

前一条只执行一轮，后一条由 `UnifiedArchiveRuntime` 持续运行，间隔单位为秒。`MessageStore` 分开记录来源、群、消息和游标，按平台、账号、群和消息 ID 去重。

## MCP 和 Windows 计划

安装 `python -m pip install ".[mcp]"` 后，可用 `qq-wechat-reader-mcp --config reader.json` 提供 stdio 服务。先同步建立独立库。工具提供列群、查原话、查分享和前后文、指定群补导、保存本机附件和启动独立导入。查询和写入均使用 `store_path`。

可选建名为 `QQWeChatReader-ArchiveImport` 的 Windows 当前用户计划，用 `pythonw.exe` 执行 `"启动脚本绝对路径/run_reader_archive_task.py" --config "绝对配置路径"`。登录后触发，启用失败重试，禁止多开。脚本和 `qq-wechat-reader ... run` 共用同一个归档工作器。在配置加 `"windows_task": "QQWeChatReader-ArchiveImport"` 后，MCP 的 `start_archive_import()` 可以启动这个入库计划。

MCP 的 `start_collection(platform="wechat")` 可以触发已有的微信上游计划。需要另行部署上游采集器及其 `QQDigest-WeChatArchive` 任务，并设置 `"wechat_windows_task": "QQDigest-WeChatArchive"`。本项目提供 QQ 可读来源的导入。QQ 上游启动当前返回未配置。上游状态与归档导入结果分别查看。

在 MCP 里用 `discover_source_groups` 查可添加的群，再用 `add_group(source_id, group_id)` 加入定时导入。QQ 群需要在可读群目录中，微信群需要已有绑定来源。新增范围保存在 `store_path` 对应的库，运行中的定时导入下一轮生效。

## 嵌入和测试

`QQReader` 和 `WeChatReader` 都提供 `read_messages(group_id, start, end)`。读取原文时不复制附件。微信可先用 `attachment_status(message)` 检查本机候选，再用 `load_attachment(message, index)` 按需载入。原件已清理、图片指纹未匹配或缺少所需密钥时，加载可能失败。

```powershell
python -m pip install ".[test]"
python -m pytest tests/test_qq_wechat_reader.py
```
