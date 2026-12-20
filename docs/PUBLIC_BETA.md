# 选择发布版本

更新于 2026-12-15。旧项目与独立读取器各有自己的发布入口和许可证。

| 需要什么 | 去哪里 | 范围 |
| --- | --- | --- |
| Windows 桌面界面 | [QQ Digest 发布页](https://github.com/Deng919/qqchatbot/releases) | 按目标版本说明核对安装包、运行要求与升级方式。工作分支的功能可能尚未打包。 |
| 当前分支的 Web 或桌面源码 | [运行指南](getting-started.md) | 主项目根目录的 [LICENSE](../LICENSE) 为 MIT。 |
| 给其他项目接入消息读取 | [qq-wechat-reader](https://github.com/Deng919/qq-wechat-reader) | 独立分享版使用 [Apache-2.0](../share/LICENSE)，署名见 [NOTICE](../share/NOTICE) 和[分享说明](../share/qq-wechat-reader-share-README.md)。 |

## 使用桌面版

首次使用时设置本地登录密码，选择要收集的群，先在「群聊收集」核对一条原话。AI 可以稍后配置。升级前备份原有数据和配置。升级后核对群、最近消息、数据位置和后台更新开关。历史验收文档里的安装路径和版本号只对当时的构建有效。

## 构建独立源码包

在 QQ Digest 仓库根目录执行，选一个尚不存在的输出文件名。

```powershell
python scripts/build_reader_share.py --output QQWeChatReader-share.zip
```

[构建脚本](../scripts/build_reader_share.py)复制读取模块、独立测试、示例配置、安装元数据、说明、许可证、NOTICE 和忽略规则。构建前检查模块目录中是否混入私有文件，分发前核对压缩包清单。请勿直接打包整个工作目录。

在解压后的 `qq-wechat-reader` 目录运行 `python -m pip install .`，再按[读取器指南](qq-wechat-reader.md)配置来源。源码包不提供真实账号、聊天归档、客户端登录、微信上游采集器、自启项或配置向导。

## 反馈问题

到[项目问题页](https://github.com/Deng919/qqchatbot/issues)提供版本或分支、运行方式、平台、复现步骤和脱敏错误类别。请用合成样例替代真实群名、账号、聊天、附件和本机路径，勿上传密钥、完整日志、配置、数据库或备份。
