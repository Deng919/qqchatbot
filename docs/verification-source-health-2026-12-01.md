# 来源提醒与微信昵称验证

日期：2026-12-01。

## 已验证功能

- 微信名称：上游新表`archive_sender_names`只保存本群已出现发送者，备注优先于昵称；空闲轮询更新映射，联系人读取失败时归档、映射和游标一起回滚。旧源无表兼容，Digest重复ingest更新元信息且不改消息身份。源成功心跳保留到后续失败状态。
- 读取提醒：鉴权只读接口和持续警示；当前聚焦页面一次性弹窗，localStorage去重跨刷新，恢复复发和unknown状态保留。QQ真实刷新成败事件与长摘要job分离，旧缓存成功不清除故障，直接异常可提示；微信以源心跳为准，旧归档重复导入不能掩盖停更。

## 本轮自动测试

- 相邻relay微信归档18 passed（0.73秒）：`tests/test_wechat_archive.py`。
- Digest昵称/来源/身份/归档/迁移56项通过：`tests/test_wechat_collector.py tests/test_sender_identity.py tests/test_archive.py tests/test_archive_schema.py`。JUnit为`D:\Cache\QQDigest-WeChatNames-20261201\parent-digest.xml`。
- 来源提醒/刷新最终47 passed（24.12秒）：`tests/test_source_health.py tests/test_refresh.py`。最终JUnit和日志为`D:\Cache\QQDigest-SourceHealth-20261201\outcomes-final.*`。
- 桌面/启动/打包/后台54 passed（29.28秒）：`tests/test_desktop.py tests/test_desktop_startup.py tests/test_public_build.py tests/test_web_background_tasks.py`，JUnit和日志在同缓存的`desktop-final.*`。
- 固定解释器`D:\CodexTools\python\Scripts\python.exe`，使用命名独立basetemp。没有把其他会话的190项ReadingFix测试或代理此前完整358项写成本轮父进程完整回归。

测试先复现缺失API、名称缺失和回填需求；审查再复现手动刷新被缓存成功覆盖、刷新异常漏报、旧job延迟结束反转恢复及新故障复活旧错误。新增失败用例观察后逐项修复，最终聚焦复审未发现影响明确需求的重要问题。

## 浏览器

独立Playwright/Chrome使用合成归档验证1280px与390px：首次弹窗、关闭后警示保留、刷新不重复、恢复撤下、再次故障重弹及微信昵称显示，pageerror=0。最终脚本`D:\Cache\QQDigest-Refresh-20261201\browser_source_features.py`，合成截图在该缓存的`browser/335f12ba591d44b4a2d9170fcd69ad40`。没有使用Codex内置浏览器，没有截图真实聊天或昵称。

## 真机数据与部署

- 用户要求更新群消息/摘要。发现微信源采集进程已退出，心跳停留数天；恢复绑定来源后读取到当前日期新增记录。只使用原DPAPI材料和本地文件，不读微信进程内存、不发送消息。
- 本轮所有23个启用群同步成功，新增20336条。当前原有范围摘要补全仍在执行；成功报告与失败范围必须以批次最终记录为准，不能把模型请求成功当报告完成。
- 真实本地联系人字段及DPAPI解密可用，101个出现过的发送者均取得名字。部署仅更新`D:\Apps\QQWeChatBot-2026-11-21\src\qq_relay\wechat_native\archive.py`，停止/重启前核对模块、解释器和私人配置。聊天/中转/QQ/微信/Cockpit/Codex未重启。
- 名称回填重采11043条，已有11011条去重、新增32条，10976条显示名称；此前11011条身份、正文、时间及sender_qq顺序哈希完全一致。真实源状态带last_success_at。脱敏计数`nickname-live.json`，未把任何名字或原生ID写进本文。
- QQ真实刷新18库成功、1个非核心库失败，核心发布成功且原可用数据保留，耗时63.43秒；刷新成功信号生成后，真实来源健康汇总QQ/微信均ok，issues为空。本次真实写入为v1成功信号；v2成功/失败、异常及恢复先后以最终合成测试验证为准，安装版后续刷新将写v2。

缓存根目录`D:\Cache\QQDigest-Refresh-20261201`、`D:\Cache\QQDigest-WeChatNames-20261201`、`D:\Cache\QQDigest-SourceHealth-20261201`限制本机用户使用；原配置、归档、凭据、状态和报告继续由Git忽略。只提交源码/合成测试/文档。

- 新桌面构建成功，目录`D:\Apps\QQDigestDesktop-2026-12-01-SourceHealth-Release`，可执行文件SHA256为`E39EE591ADC09317CFC7D0A8DF5DC39B91250DE77B683F884C81D0934E7FF374`。桌面快捷方式已切换，保留既有企鹅图标；安装版healthz、鉴权groups和source-health均200，后端标识`2026-12-01-source-health-names`，两来源ok、issues=0。

## 摘要质量研究与边界

本轮长范围请求有无效JSON失败，部分失败请求输出达到现有8192 token上限；这支持截断风险判断，不能单凭用量证明每次失败原因。失败范围按天补跑，补跑脚本临时将输出预算放宽到16384，保留原JSON、引用和发布校验，不修改生产默认预算或声称零漏项。

用户进一步要求研究不漏重要内容及不设人为输出上限。原始论文和源码对照见[设计记录](superpowers/specs/2026-12-01-source-health-and-wechat-names.md)追加节。建议取消固定总条数裁剪，完整事项清单可分批保存、按主题分页，短概览独立；模型单次生成仍有技术预算。事项召回、结论依据和附件未读范围分别呈现。以上为研究建议，新的摘要策略及召回效果尚未实现/验证。
