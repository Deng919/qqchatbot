# 独立 QQ / 微信消息读取模块

更新：2026-12-20。

`qq_wechat_reader/` 是与 QQ Digest 页面、摘要和 AI 渠道分离的本地消息采集、归档和读取模块。它提供两个来源适配器：

- `QQReader` 读取已经解密的 NTQQ 本地数据库，数据库以只读模式打开。
- `WeChatArchiveReader` 读取独立微信采集器生成的 SQLite 归档，使用只读事务和来源绑定校验。

两个平台适配器都返回统一的 `MessageRecord`，其中明确保存平台、账号、群、原生消息 ID、时间、发送者身份、群名片、昵称/备注字段、消息类型、附件元数据、来源 ID 和原始来源定位。QQ 与微信身份不会因为名称相同而合并。

微信对外只有一个 `WeChatReader`。它在内部读取微信归档数据库，并在调用附件加载时使用同一个 `WeChatNativeAttachmentProvider` 访问微信客户端缓存。归档数据库和微信客户端缓存是两个不同的物理来源，写入时间可能不同，所以消息记录保存附件状态，不把未找到的附件当成已保存。调用方不需要同时管理“微信归档读取器”和“附件桥接器”。

## 作为 Python 模块调用

```python
from datetime import datetime, timezone
from qq_wechat_reader import MessageStore, ReaderService, WeChatReader
from qq_wechat_reader.adapters import QQReader, WeChatSourceConfig

qq = QQReader(r"D:/Cache/output/2942194160", account_id="2942194160")
wechat = WeChatReader(WeChatSourceConfig(
    source_id="wechat-local",
    account_id="local-wechat-account",
    group_id="wechat-internal-group",
    native_group_id="group@chatroom",
    group_name="示例微信群",
    archive_path=r"D:/ExistingProject/data/wechat-group-archive/archive.sqlite",
    account_dir=r"D:/weichat/xwechat_files/ACCOUNT",
    attachment_cache_dir=r"D:/Cache/QQDigest/attachments",
))

store = MessageStore("reader.sqlite")
service = ReaderService([qq, wechat], store)
groups = service.discover_groups()
result = service.sync_all(window_days=30, now=datetime.now(timezone.utc))
store.close()
```

`MessageStore` 使用独立 SQLite 表保存来源、群、原始消息、游标和同步运行记录。消息主键由平台、账号、群和原生消息 ID 组成，重复同步会被跳过。

如果希望由一个进程同时负责同步和读取，可以使用 `UnifiedArchiveRuntime` 或 CLI 的 `run` 命令。它会按间隔调用两个来源适配器，把新消息增量写入 `MessageStore`，其他代码继续通过同一个 `ReaderService` 读取。停止进程不会删除归档。

```powershell
qq-wechat-reader --config reader.json run --days 30 --interval 600
qq-wechat-reader --config reader.json run --once
```

这个统一运行层不会替代 QQ 或微信客户端本身的本地数据来源。QQ 需要可读取的 NTQQ 数据目录，微信需要正在更新的微信归档数据库。把它们放进同一个运行包解决的是启动、同步和读取入口分散的问题。

## CLI

配置文件使用 JSON，路径和账号必须由使用方自行填写：

```json
{
  "store_path": "D:/Cache/MessageReader/reader.sqlite",
  "sources": [
    {"kind": "qq", "db_dir": "D:/Cache/output/ACCOUNT", "account_id": "ACCOUNT"},
    {"kind": "wechat", "source_id": "wechat-local", "account_id": "local",
     "group_id": "wechat-internal-group", "native_group_id": "group@chatroom",
     "group_name": "示例微信群", "archive_path": "D:/ExistingProject/data/wechat-group-archive/archive.sqlite"}
  ]
}
```

```powershell
qq-wechat-reader --config reader.json discover
qq-wechat-reader --config reader.json health
qq-wechat-reader --config reader.json read --source-id wechat:wechat-local \
  --group-id internal-1 --start 2026-12-01T00:00:00+08:00 --end 2026-12-02T00:00:00+08:00
qq-wechat-reader --config reader.json sync --days 30
```

`read` 输出 JSON Lines。每行对应一条原始消息，包含来源、群、原生消息 ID、时间、发送者身份、消息类型、正文和附件元数据，适合直接交给后续整理模块或保存为审查文件。

为微信来源配置 `account_dir` 后，`WeChatReader` 会自动启用本地附件提供者。文件从 `msg/file` 按文件名和大小匹配，图片从 `msg/attach` 按会话目录和图片指纹匹配。微信 4.x 的 V2 `.dat` 图片在 `load_attachment()` 时才解密。需要图片密钥时，可在创建来源时注入 `image_key`，或注入 `cfg_dword` 与 `wxid` 让读取器离线派生密钥。读取器不会自行扫描进程内存，也不会在读消息时打开或复制附件。

## 附件采用延迟加载

读取消息时只保存附件元数据，不复制图片或文件本体。`AttachmentResolver.resolve_message(message)` 只检查消息已有的本地路径并返回 `available`、`missing` 或 `remote_only` 状态。需要查看时再调用 `AttachmentResolver.materialize(reference)`，它会把已存在且通过 MD5 校验的本地文件复制到临时缓存。远程附件不会由读取模块自动下载，也不会把未找到的附件标记为已保存。

```python
from qq_wechat_reader import AttachmentResolver

resolver = AttachmentResolver("D:/Cache/QQDigest/attachments")
items = resolver.resolve_message(message)  # 只检查，不复制
local_file = resolver.materialize(message.attachments[0])  # 明确需要时才复制
```

`WeChatReader.load_attachment(message, index)` 是统一的按需入口。没有配置 `account_dir` 时，它只处理消息自带的本地路径。配置后，归档数据库和微信附件缓存由同一入口组合，调用方不需要感知两个来源。找不到附件返回明确的 `missing` 或 `remote_only` 状态，找不到图片密钥时抛出 `waiting_for_wechat_key`，不会把失败伪装成成功。

## 边界

读取模块不生成摘要、不调用 AI、不发送消息、不访问 QQ Digest 页面。QQ 数据库和微信归档均只读。微信原始采集器仍是独立进程，读取模块只消费它已经写入的归档；读取模块不能凭空补出采集器尚未保存的消息。

