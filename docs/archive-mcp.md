# QQ Digest 本机查阅 MCP

`qq-digest` 通过标准输入输出向 Codex 提供只读查询。它读取 QQ Digest 已采集的 QQ 群和已接入的微信群归档，桌面窗口关闭时也可查。它不会启动采集、网页服务、摘要或其他后台任务。

## 使用

在接入了这个 MCP 的 Codex 对话中，可以直接问「查 QQ Digest 里某个群今天发的活动报名链接，给我发件人和原话前后文」。打开新会话时由 Codex 启动 MCP，只有实际调用工具才读取归档。

| 工具 | 用途 |
| --- | --- |
| `list_groups(name, page, page_size)` | 按群名片段找群 ID。返回平台、采集开关、最新归档消息时间和最近同步时间。 |
| `search_messages(query, group_id, date_from, date_to, page, page_size)` | 按原文关键词找相关片段。关键词 2 至 100 字符，日期含首尾。可省略关键词来浏览某群单日，此时需提供群 ID 和 `date_from`。 |
| `get_message_context(group_id, msg_id, direction, cursor)` | 返回原消息和同群前后文，带归档署名、时间、链接与附件标记。默认 `around`，向前用 `before` 加 `first_id`，向后用 `after` 加 `last_id`。 |

日期筛选使用归档时区。查询列表最多每页 30 项，搜索结果是片段，长原文标记 `text_truncated`。上下文中的图片和文件只有归档元信息。工具不会访问原附件，也不会自动访问消息中的网址。启用或停用采集只影响后续导入，已保留的历史消息仍可查。查询未命中时，先核对群、日期和消息是否已归档。

微信数据来自独立的本机中转归档。最近导入成功也可能只读到了已有记录，应同时核对最新归档消息和上游状态。[微信群整理](wechat-sources.md)

## 安装和注册

在源码环境安装 MCP 可选依赖 `pip install -e '.[mcp]'`。本机 Codex Python 已有兼容版本。用实际工作区设定 `PYTHONPATH`，再注册服务器。本机示例：

```powershell
codex mcp add qq-digest --env PYTHONPATH=D:\Desktop\AI\chatbot --env PYTHONDONTWRITEBYTECODE=1 -- D:\CodexTools\python\Scripts\python.exe -m qq_digest.archive_mcp --active-desktop
codex mcp get qq-digest
```

`--active-desktop` 每次调用时读取本机当前登记的桌面版本和启动配置，跟随版本或存储位置切换。没有登记桌面版时，改用 `--config` 加已存在的 `config.yaml` 绝对路径。当前会话的工具列表可能仍是启动时加载的版本，注册后可开新 Codex 对话调用。

项目内的 [qq-digest-archive skill](../skills/qq-digest-archive/SKILL.md) 记录查群、筛日期和核对原文的工作方式。

## 数据边界

连接用 SQLite `mode=ro` 和 `query_only`，每次从当前归档开启读事务。工具只返回查询所需的群名、消息片段或上下文、归档来源字段，不返回内部原始 JSON 或附件路径。MCP 自身不把数据发送给网络服务。使用它的 Codex 会话会收到查到的消息，注册时应选可信的 MCP 客户端及用户环境。
