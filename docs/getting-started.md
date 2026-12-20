# 从源码运行 QQ Digest

更新于 2026-12-15。以下命令在项目根目录的 PowerShell 中执行，使用 Python 3.11 或更高版本和已激活的虚拟环境。已有桌面版配置时，先确认数据位置，避免误建一份空归档。

## 1. 安装并准备配置

```powershell
python -m pip install -e ".[test]"
if (-not (Test-Path config/config.yaml)) { Copy-Item config/config.example.yaml config/config.yaml }
```

[示例配置](../config/config.example.yaml)默认关闭 NTQQ，没有真实群。首次使用时，运行下面的命令，在隐藏输入提示中设置本地登录密码。将输出的哈希填入 `security.web_password_hash`，保留引号。已有可用密码时跳过。

```powershell
python -c "from getpass import getpass; from qq_digest.web.auth import PasswordHasher; print(PasswordHasher.hash(getpass('Local password: ')))"
```

Web 会话还需要独立的随机密钥。首次试用可在当前终端生成，值只在该进程及其子进程中生效。长期使用可将固定随机值放在受保护的项目外文件中，用 `security.session_secret_file` 指向该文件。值至少 32 个字符且无空白，环境变量优先。更换它会让旧会话失效。

```powershell
$env:QQ_DIGEST_SESSION_SECRET = python -c "import secrets; print(secrets.token_urlsafe(32))"
qq-digest serve --config-path config/config.yaml
```

在本机浏览器打开 [默认地址](http://127.0.0.1:8765)，使用刚设置的密码。改过 `web.host` 或 `web.port` 时按配置访问。只使用本地收集和查阅可以跳过 Cockpit 密钥，保留示例的 `ai.model` 字段。

## 2. 接入消息

- QQ 可在「设置 → 数据源与首次设置」选择来源与群。已有可读的 NTQQ 数据时，配置 `ntqq.enabled`、`ntqq.qq_number` 和 `ntqq.db_dir`。先确认发现的群与账号对应，首次导入可选择 1 至 31 天。
- 微信在配置顶层加入 [wechat_sources 示例](wechat-sources.md)，重启后到「群聊」核对。首次接入时选一个群和较短的日期范围，确认已知消息的时间和署名。
- `groups` 用于初始化。已有群的启用状态、回查天数、摘要与附件选项在界面中管理。关闭自动采集不会删除已保存的消息。

## 3. 确认更新

「资料库 → 群聊收集」可核对原文。若首次导入显示成功但新增为零，先区分“已存在的重复记录”和“读到的总数为零”。选一个已知有消息的群和日期核验。群列表中上次导入时间推进、最新消息时间不变，可能只是没有新消息。查看[来源状态](source-health.md)再决定是否补导。

| 命令 | 用途与限制 |
| --- | --- |
| `qq-digest doctor --config-path config/config.yaml` | 综合检查，会打开或初始化归档，也检查 Cockpit。缺少 AI 配置可使检查退出码非零，需分项看结果。 |
| `qq-digest discover-groups --config-path config/config.yaml` | 列出可发现的 NTQQ 群。 |
| `qq-digest sync --config-path config/config.yaml --group-id 100` | 从现有 NTQQ 数据同步示例 QQ 群，不刷新上游。把 100 换成已启用的 QQ 群号。微信导入请在群聊页操作。 |
| `qq-digest serve --config-path config/config.yaml` | 启动 Web 服务，终端退出后该服务停止。 |

Windows 源码桌面入口需另装 `python -m pip install -e ".[desktop]"`，入口为 `qq-digest-desktop`。开机自启开关仅支持已安装的桌面版。勾选「登录 Windows 后在后台更新消息」，保持「自动采集」开启，「登录时打开主窗口」可以关闭。普通 Web 服务退出后不会继续调度。新装、升级或切换版本后请核对后台开关及最近同步结果。

## 可选的整理服务

在「设置 → AI 连接」配置本机 Cockpit，模型和地址以自己的服务为准。界面保存的凭据优先。连接测试只能确认服务响应，摘要还要通过结构及引用检查。若只需保存原话，可以直接收藏。

使用 MyCortex 时，在示例配置的 `mycortex` 段同时填写 `core_dir`、`store_dir` 和 `node_path` 的绝对路径。手动提交每次选同群 1 至 40 条非系统消息，Cockpit 提炼后再向目标库提交。群详情中的自动保存默认关闭，开启后只处理符合条件的新报告候选，所引原话也要在开启后发送。以目标库回执核对结果。

## 数据放在哪里

当配置文件在 `config/` 下，数据目录为该目录的上一级。其他位置的配置以文件所在目录为数据目录。主库用 `archive/archive.sqlite`，报告在 `reports/`，资源与经验默认写入 `knowledge/`。换机器前先备份配置、归档、报告和资料，保留外部来源和目录的对应关系。备份可能含账号、聊天、附件或凭据，请勿上传。

要查阅另一份已有归档，先确认启动配置和 MCP 指向同一数据目录。[返回文档索引](README.md)
