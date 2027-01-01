# 独立读取 QQ 和微信消息

更新于 2026-12-15。可从[独立仓库](https://github.com/Deng919/qq-wechat-reader)安装，或使用 QQ Digest 源码中的同名模块。[本机归档 MCP](archive-mcp.md)与独立导入共用同一份 SQLite 库。

## 准备来源

QQ 要有可读的 NTQQ 数据目录。微信要有上游采集器写出的兼容 SQLite 归档。Discord 来源读取本机 Discord Desktop 数据目录，不需要 Bot Token，也不调用 Discord API。`run` 能定时读取这些来源，不启动 QQ、微信或 Discord 客户端。只使用需要的平台时，删去其他项即可。

在独立仓库或解压后的分享包根目录运行以下命令。使用 QQ Digest 源码时，在项目根目录安装，再把 [share/reader.example.json](../share/reader.example.json) 复制到仓库外的工作目录，切换到该目录执行后续命令。

```powershell
python -m pip install -e .
if (-not (Test-Path reader.json)) { Copy-Item reader.example.json reader.json }
```

本地 `reader.json` 应保存在版本控制之外。以下示例使用虚构路径和标识，路径应换成现有来源和可写的输出位置。相对路径按启动时的工作目录解析。

```json
{
  "store_path": "D:/Example/Reader/reader.sqlite",
  "sources": [
    {"kind": "qq", "db_dir": "D:/Example/NTQQ", "account_id": "10001", "timezone": "Asia/Shanghai"},
    {"kind": "wechat", "source_id": "wechat-local", "account_id": "example-account",
     "group_id": "wechat-group-1", "native_group_id": "synthetic@chatroom",
     "group_name": "示例微信群", "archive_path": "D:/Example/WeChatArchive/archive.sqlite"}
    ,{"kind": "discord", "source_id": "discord-desktop", "account_id": "desktop",
     "desktop_path": "C:/Users/YOUR_USER/AppData/Roaming/discord", "guild_id": "",
     "attachment_cache_dir": "D:/Cache/QQWeChatReader/discord-attachments",
     "full_cache": false, "include_dms": true}
  ]
}
```

QQ 来源 ID 为 `qq:账号标识`。微信原样使用 `source_id`，每个微信来源对应一个群。Discord 来源使用本地客户端目录和 `source_id`。多个来源须使用不同 ID。`group_id` 为读取器内部字符串，`native_group_id` 才用于查询微信上游。可选 `expected_binding` 用于核对预期归档绑定。`desktop_path` 默认使用 Windows 的 `%APPDATA%/discord`，也可以显式指定其他 Discord Desktop 数据目录。

Discord Desktop 缓存中能分类的文字频道、公告频道、线程和论坛帖子会作为独立群条目。帖子首条消息和楼内回复都保存到同一个 `group_id`。默认扫描带有 Discord 路由的缓存文件，`full_cache` 用于扩大到全部候选缓存文件。缓存中已经存在的附件可以在配置 `attachment_cache_dir` 后，通过 `load_attachment` 或 MCP 的附件保存工具复制出来。缓存被 Discord 清理后，消息仍保留，附件状态会显示为缺失。

读取 Chromium Block Cache 需要项目依赖的 `ccl_chromium_reader`。执行 `python -m pip install -e .` 时会自动安装。读取器会复制被 Discord 占用的 `Cache_Data/data_*` 文件到 `snapshot_cache_dir` 后解析，不会修改 Discord 原目录。

本地缓存不是服务器完整历史。需要更多内容时，在 Discord Desktop 中打开目标服务器和论坛帖子，向上滚动加载需要的历史，再运行 `qq-wechat-reader --config reader.json run --once`。持续浏览时可以让 `run --interval 30` 轮询导入，后续轮次按文件变化和消息 ID 增量去重。Discrawl 的 wiretap 也将本地缓存定义为已被 Desktop 缓存的消息证据，而不是完整实时历史。[wiretap 说明](https://github.com/openclaw/discrawl/blob/main/docs/guides/wiretap.md)

## 先查一条，再决定是否同步

```powershell
qq-wechat-reader --config reader.json health
qq-wechat-reader --config reader.json discover
qq-wechat-reader --config reader.json read --source-id wechat-local --group-id wechat-group-1 --start 2026-12-01T00:00:00+08:00 --end 2026-12-01T23:59:59+08:00
```

`health` 检查来源能否读取。`discover` 列出群及最近消息信息。`read` 直接查所选来源，按行输出 JSON，时间不带时区时按 UTC 处理。输出可能含原文、账号、路径和来源定位，分享前请脱敏。只读消息无需 `store_path`。设置该字段时 CLI 会打开或创建独立库，发现群和检查健康也可能写入元信息。

```powershell
qq-wechat-reader --config reader.json sync --days 30
qq-wechat-reader --config reader.json run --once
qq-wechat-reader --config reader.json run --interval 600
```

三条命令按需选一。`sync` 和 `run --once` 各执行一轮，`run` 持续运行，按秒设置间隔。同步要求 `store_path`，只处理启用范围内的群。QQ 未配置群名单时默认全选，已停订的群除外。只需单群时用 `read` 或 Python 的 `ReaderService.sync(source_id, group_id)`。

首次同步默认回看 30 天，有游标后从游标时间前 60 分钟重读，按平台、账号、群和消息 ID 去重。增大 `--days` 不会重置现有游标。`read --archived` 从独立库回放，而普通 `read` 查当前来源。Python 程序可调用 `MessageStore.read(source_id, group_id, start, end)` 回放同一归档。

启用独立自启时，用 Windows 计划任务启动[后台脚本](../scripts/run_reader_archive_task.py)，传入脚本绝对路径、`--config` 和配置绝对路径。脚本和 `qq-wechat-reader ... run` 共用 `qq_wechat_reader.worker`，会加锁、同步、写入 `collection-status.json` 并按周期继续运行。锁默认最多等待 180 秒，可在配置中用 `pipeline_lock_timeout_seconds` 调整。超时会记录 `pipeline_busy` 并继续下一轮。使用 `pythonw.exe`，选择当前用户登录时触发、失败重试和禁止多开。需要 MCP 的 `start_archive_import()` 手动触发时，将任务名和配置的 `windows_task` 同时设为 `QQWeChatReader-ArchiveImport`。配置可用 `interval_seconds` 和 `window_days` 控制周期和初始回查，用 QQ 来源的 `group_ids` 限定同步群。微信上游仍通过单独的采集计划运行。

只需查阅时，可用 `search_groups` 定位未归档 QQ 群，再用 `mode="source"` 临时读快照。`remove_group` 停止后续归档并保留历史。工作器每轮重新核对群目录。支持硬链接且无活动日志的已发布快照可与刷新并发读取，其他情况仍使用原同步锁。

如果需要通过 Codex 增加归档群，在 [MCP](archive-mcp.md#添加要归档的群)中查找该群并调用 `add_group`。新增范围保存在独立库，运行中的定时任务下一轮读取。微信新群需要先配置自己的可读上游归档。

## Python 示例

下面的代码复用上面的 JSON，只查示例微信群，打印时间、展示名和消息 ID。`Path` 用于传入归档路径。读取器统一入口为 `WeChatReader`，只读原文时无需附件目录。

```python
import json
from datetime import datetime
from pathlib import Path
from qq_wechat_reader import WeChatReader
from qq_wechat_reader.adapters import WeChatSourceConfig

config = json.loads(Path("reader.json").read_text(encoding="utf-8"))
item = next(s for s in config["sources"] if s.get("source_id") == "wechat-local")
source = WeChatSourceConfig(
    source_id=item["source_id"], account_id=item["account_id"],
    group_id=item["group_id"], native_group_id=item["native_group_id"],
    group_name=item["group_name"], archive_path=Path(item["archive_path"]),
    account_dir=Path(item["account_dir"]) if item.get("account_dir") else None,
    attachment_cache_dir=Path(item["attachment_cache_dir"]) if item.get("attachment_cache_dir") else None,
    expected_binding=item.get("expected_binding"),
)
reader = WeChatReader(source)
start = datetime.fromisoformat("2026-12-01T00:00:00+08:00")
end = datetime.fromisoformat("2026-12-01T23:59:59+08:00")
for message in reader.read_messages(source.group_id, start, end):
    print(message.timestamp, message.sender.display_name, message.message_id)
```

QQ 使用 `qq_wechat_reader.adapters.QQReader(db_dir, account_id)`，同样调用 `read_messages(group_id, start, end)`。两者都返回 `MessageRecord`。发送者的 `sender_id`、`qq_number`、`nickname`、`group_card`、`remark` 和 `display_name` 分开定义，来源未提供的字段可为空。微信原生定位见 `message.raw["wechat"]`。

## 需要原件时

在微信来源中增加 `account_dir` 和 `attachment_cache_dir`。前者指向含 `msg/file`、`msg/attach` 的账号目录，后者是独立的可写缓存。读消息只取附件引用，不自动下载或复制原件。

1. 对有附件的消息调用 `reader.attachment_status(message)`，检查每项的 `resolution.status`。`available` 表示找到本地候选，`missing` 表示未找到，`remote_only` 表示只见远程线索。
2. 明确需要某一件时调用 `reader.load_attachment(message, 0)`，成功返回缓存文件的 `Path`。加载失败可捕获 `qq_wechat_reader.AttachmentUnavailable`。`waiting_for_wechat_key` 是此异常的提示，和检查状态分开处理。
3. QQ 已有本地路径的附件可用 `AttachmentResolver(cache_dir, allowed_roots=...)` 检查，调用 `materialize(reference)` 才复制。远程引用不会自动下载。

微信 V2 图片需要匹配的本机文件和可用的图片密钥。合成文件测试通过，真实图片指纹匹配仍待验证。请勿把附件缓存当成永久备份。
