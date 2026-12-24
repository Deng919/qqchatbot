# 当前架构与验证范围

更新于 2026-12-15，按本工作分支的源码核对。桌面安装包可能落后于源码，实际部署请核对运行版本与启动配置。

## 三种读取方式

```text
可读的 NTQQ 数据目录 ──┬── QQ Digest 采集与导入 ── 主归档 ── 界面、摘要、资料
微信上游 SQLite 归档 ──┘
       同一组可读来源 ───── qq_wechat_reader ─┬─ read 按群读取
                                             └─ sync / run 写独立 MessageStore ── 日常 MCP
微信客户端本地附件目录 ──── WeChatReader 按需加载 ── 附件缓存
```

- 微信采集端独立维护上游归档。独立 MCP 与定时导入共用独立库。旧主应用的摘要、收藏和兼容 MCP 查看主库，旧报告仍可打开。
- 主归档默认位于数据目录下的 `archive/archive.sqlite`。独立库由 `store_path` 指定，拥有自己的表和游标。请分开设置两个库，独立同步不会让 MCP 自动看到新消息。
- 上游从未保存的微信消息不会出现在这两条路径中。消息和附件缓存可能在不同时间写入或清理。

## 代码入口

| 任务 | 源码 | 关键约定 |
| --- | --- | --- |
| 启动界面 | [Web](../qq_digest/web/app.py)、[桌面](../qq_digest/desktop.py)、[CLI](../qq_digest/cli.py) | FastAPI 和 Jinja 提供页面，Windows 桌面使用 pywebview。登记版本可用 `launcher.json` 指向已有配置。 |
| 选择来源 | [组装](../qq_digest/application_runner.py)、[微信来源](../qq_digest/collector/wechat.py)、[模块适配](../qq_digest/collector/reader_module.py) | `build_collector` 默认使用原有采集器。`reader_module_enabled` 默认关闭，开启后该工厂返回 `ReaderModuleCollector`。部分命令直接建立 NTQQ 采集器。 |
| 同步 | [增量同步](../qq_digest/sync.py)、[后台更新](../qq_digest/background_sync.py) | 主应用 QQ 有游标时重读一段重叠时间，微信每轮按群回查天数。后台更新只同步，主窗口和微信上游可各自启停。 |
| 查原话与分享 | [归档](../qq_digest/archive.py)、[群聊收集](../qq_digest/message_collection.py)、[MCP](../qq_digest/archive_mcp.py) | 用群及消息 ID 定位。可按文件名、后缀、链接或归档署名筛选。附近发言只作线索。 |
| 独立开发 | [读取服务](../qq_wechat_reader/service.py)、[定时运行](../qq_wechat_reader/runtime.py)、[微信入口](../qq_wechat_reader/wechat_reader.py) | `QQReader` 和 `WeChatReader` 返回统一记录。`ReaderService.read` 查来源，`UnifiedArchiveRuntime` 反复执行同步。 |
| 整理 | [手动摘要](../qq_digest/manual_summary.py)、[候选](../qq_digest/candidates.py)、[MyCortex](../qq_digest/mycortex.py) | 使用 Cockpit。候选保留来源，MyCortex 自动保存默认关闭。 |

## 网络与数据边界

- 普通群头像浏览用本地缓存。「设置 → 外观 → 更新群头像」会把已添加的 QQ 群号发给腾讯头像服务。微信不参与此操作。
- 独立读取器不会自动下载远程附件。主应用的群设置中，读取图片和文件默认关闭。开启后，导入过程可处理对应附件，图片和扫描页可能交给 Cockpit 识别。二手信息页还可能尝试从腾讯补取缺失的图片。
- MCP 的查询使用只读连接。按群更新复用前后台存储锁，从可读来源补导消息。按需下载在核对原消息和附件校验值后保存本机副本。调用客户端能看到返回内容，备份和下载文件按私人数据保管。

## 验证范围

本次专项测试及已复现的首次设置问题见[项目记忆](../MEMORY.md)。微信真实图片的指纹匹配、Windows 登录后的进程状态和当前安装包均不能从源码测试推断。检查实际消息是否更新请看[来源排查](source-health.md)。
