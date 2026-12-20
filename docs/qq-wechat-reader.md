# 独立 QQ / 微信消息读取模块

更新：2026-12-20。

`qq_wechat_reader/` 是与 QQ Digest 页面、摘要和 AI 渠道分离的本地消息读取模块。它提供两个来源适配器：

- `QQReader` 读取已经解密的 NTQQ 本地数据库，数据库以只读模式打开。
- `WeChatArchiveReader` 读取独立微信采集器生成的 SQLite 归档，使用只读事务和来源绑定校验。

两个适配器都返回统一的 `MessageRecord`，其中明确保存平台、账号、群、原生消息 ID、时间、发送者身份、群名片、昵称/备注字段、消息类型、附件元数据、来源 ID 和原始来源定位。QQ 与微信身份不会因为名称相同而合并。

## 作为 Python 模块调用

```python
from datetime import datetime, timezone
from qq_wechat_reader import MessageStore, ReaderService
from qq_wechat_reader.adapters import QQReader, WeChatArchiveReader, WeChatSourceConfig

qq = QQReader(r"D:/Cache/output/2942194160", account_id="2942194160")
wechat = WeChatArchiveReader(WeChatSourceConfig(
    source_id="wechat-local",
    account_id="local-wechat-account",
    group_id="wechat-internal-group",
    native_group_id="group@chatroom",
    group_name="示例微信群",
    archive_path=r"D:/ExistingProject/data/wechat-group-archive/archive.sqlite",
))

store = MessageStore("reader.sqlite")
service = ReaderService([qq, wechat], store)
groups = service.discover_groups()
result = service.sync_all(window_days=30, now=datetime.now(timezone.utc))
store.close()
```

`MessageStore` 使用独立 SQLite 表保存来源、群、原始消息、游标和同步运行记录。消息主键由平台、账号、群和原生消息 ID 组成，重复同步会被跳过。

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

## 附件采用延迟加载

读取消息时只保存附件元数据，不复制图片或文件本体。`AttachmentResolver.resolve_message(message)` 只检查消息已有的本地路径并返回 `available`、`missing` 或 `remote_only` 状态。需要查看时再调用 `AttachmentResolver.materialize(reference)`，它会把已存在且通过 MD5 校验的本地文件复制到临时缓存。远程附件不会由读取模块自动下载，也不会把未找到的附件标记为已保存。

```python
from qq_wechat_reader import AttachmentResolver

resolver = AttachmentResolver("D:/Cache/QQDigest/attachments")
items = resolver.resolve_message(message)  # 只检查，不复制
local_file = resolver.materialize(message.attachments[0])  # 明确需要时才复制
```

## 边界

读取模块不生成摘要、不调用 AI、不发送消息、不访问 QQ Digest 页面。QQ 数据库和微信归档均只读。微信原始采集器仍是独立进程，读取模块只消费它已经写入的归档；读取模块不能凭空补出采集器尚未保存的消息。

