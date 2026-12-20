# QQ / WeChat Reader

Maintainer: [Deng919](https://github.com/Deng919)

License: PolyForm Noncommercial 1.0.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

用途限制：允许非商业使用、学习、研究、测试、修改和分享。商业使用需要先取得单独授权。

这是一个可嵌入其他应用或交给 AI 二次开发的 QQ / 微信本地消息读取与同步模块。

它包含：

- `QQReader`，读取已经准备好的 NTQQ 本地数据库
- `WeChatReader`，读取微信归档数据库，并按需加载微信本地附件
- `UnifiedArchiveRuntime`，在一个进程中定时同步 QQ/微信来源并写入标准化 SQLite 归档
- `MessageStore`，保存来源、群、原始消息、游标和去重状态
- `qq-wechat-reader` CLI

这个分享包刻意不包含客户端登录、开机自启、账号发现、配置向导和 AI 摘要。使用者需要提供自己的本地数据路径，也可以让自己的 AI 根据本机环境生成配置或接入已有采集器。

## 安装

```powershell
python -m pip install .
```

## 配置

复制 `reader.example.json`，填写自己的路径。示例配置不会包含任何真实账号信息。

```powershell
Copy-Item reader.example.json reader.json
```

## 使用

```powershell
qq-wechat-reader --config reader.json discover
qq-wechat-reader --config reader.json health
qq-wechat-reader --config reader.json run --once
qq-wechat-reader --config reader.json run --interval 600
```

可选地安装测试依赖并运行独立模块测试：

```powershell
python -m pip install ".[test]"
python -m pytest tests/test_qq_wechat_reader.py
```

`run` 会把来源消息增量写入 `store_path`。其他程序可以导入 `qq_wechat_reader`，直接读取 `ReaderService` 或使用 `WeChatReader` 的按需附件接口。

## 数据来源

- QQ 需要已经可读的 NTQQ 数据目录
- 微信需要微信归档采集器写出的 `archive.sqlite`
- 微信附件需要额外配置微信账号目录。图片解密需要显式图片密钥、桥接 key provider，或 `cfg_dword` 与 `wxid`

消息读取不会自动复制图片和文件。调用 `WeChatReader.load_attachment(message, index)` 时才会加载附件。
