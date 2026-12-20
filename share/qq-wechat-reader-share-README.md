# QQ / WeChat Reader

维护者 [Deng919](https://github.com/Deng919) · [独立仓库](https://github.com/Deng919/qq-wechat-reader) · [Apache-2.0](LICENSE) · [署名与声明](NOTICE)

这是供其他程序调用的 Python 3.11+ 消息读取模块。可以按群和时间读原话，也可以定时把来源中的消息写入独立 SQLite 库。无需运行 QQ Digest。

## 先准备自己的来源

- QQ 使用已可读的 NTQQ 数据目录和对应账号标识。
- 微信使用兼容的上游群聊归档。一个来源项对应一个微信群。上游采集器需要另行运行。
- 只用一个平台时删除另一项。仅查微信原文时可以省略 `account_dir`、`attachment_cache_dir` 和 `wxid`。需要本地附件时再填写对应目录。

此包不提供客户端登录、微信上游采集、开机启动、配置向导或 AI 摘要。程序不会自动下载远程附件。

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

`read` 直接读取来源，输出每行一个 JSON 对象。QQ 来源 ID 是 `qq:账号标识`，微信使用配置里的 `source_id`。请勿公开真实配置、原始输出、数据库和附件。

## 定时同步

设置 `store_path` 指向单独的可写库。以下命令会处理各来源发现的所有群。如果只需一个群，使用上面的 `read` 或 `ReaderService.sync(source_id, group_id)`。

```powershell
qq-wechat-reader --config reader.json run --once
qq-wechat-reader --config reader.json run --interval 600
```

前一条只执行一轮，后一条由 `UnifiedArchiveRuntime` 持续运行，间隔单位为秒。`MessageStore` 分开记录来源、群、消息和游标，按平台、账号、群和消息 ID 去重。

## 嵌入和测试

`QQReader` 和 `WeChatReader` 都提供 `read_messages(group_id, start, end)`。读取原文时不复制附件。微信可先用 `attachment_status(message)` 检查本机候选，再用 `load_attachment(message, index)` 按需载入。原件已清理、图片指纹未匹配或缺少所需密钥时，加载可能失败。

```powershell
python -m pip install ".[test]"
python -m pytest tests/test_qq_wechat_reader.py
```
