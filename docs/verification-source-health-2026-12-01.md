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
- 本轮所有23个启用群同步成功，新增20336条。摘要按下文最终核验结果统计，模型响应成功本身不计作报告发布。
- 真实本地联系人字段及DPAPI解密可用，101个出现过的发送者均取得名字。部署仅更新`D:\Apps\QQWeChatBot-2026-11-21\src\qq_relay\wechat_native\archive.py`，停止/重启前核对模块、解释器和私人配置。聊天/中转/QQ/微信/Cockpit/Codex未重启。
- 名称回填重采11043条，已有11011条去重、新增32条，10976条显示名称；此前11011条身份、正文、时间及sender_qq顺序哈希完全一致。真实源状态带last_success_at。脱敏计数`nickname-live.json`，未把任何名字或原生ID写进本文。
- QQ真实刷新18库成功、1个非核心库失败，核心发布成功且原可用数据保留，耗时63.43秒；刷新成功信号生成后，真实来源健康汇总QQ/微信均ok，issues为空。本次真实写入为v1成功信号；v2成功/失败、异常及恢复先后以最终合成测试验证为准，安装版后续刷新将写v2。

缓存根目录`D:\Cache\QQDigest-Refresh-20261201`、`D:\Cache\QQDigest-WeChatNames-20261201`、`D:\Cache\QQDigest-SourceHealth-20261201`限制本机用户使用；原配置、归档、凭据、状态和报告继续由Git忽略。只提交源码/合成测试/文档。

- 新桌面构建成功，目录`D:\Apps\QQDigestDesktop-2026-12-01-SourceHealth-Release`，可执行文件SHA256为`E39EE591ADC09317CFC7D0A8DF5DC39B91250DE77B683F884C81D0934E7FF374`。桌面快捷方式已切换，保留既有企鹅图标；安装版healthz、鉴权groups和source-health均200，后端标识`2026-12-01-source-health-names`，两来源ok、issues=0。

## 摘要质量研究与边界

本轮长范围请求有无效JSON失败，部分失败请求输出达到现有8192 token上限；这支持截断风险判断，不能单凭用量证明每次失败原因。失败范围按天补跑，补跑脚本临时将输出预算放宽到16384，保留原JSON、引用和发布校验，不修改生产默认预算或声称零漏项。

用户进一步要求研究不漏重要内容及不设人为输出上限。原始论文和源码对照见[设计记录](superpowers/specs/2026-12-01-source-health-and-wechat-names.md)追加节。建议取消固定总条数裁剪，完整事项清单可分批保存、按主题分页，短概览独立；模型单次生成仍有技术预算。事项召回、结论依据和附件未读范围分别呈现。以上为研究建议，新的摘要策略及召回效果尚未实现/验证。


## 长批次恢复记录

初始16个范围任务中，15个返回结果、9个发布成功、6个失败；最后一个未完成范围与失败范围转为逐日补全。旧批次在用量账本没有挂起调用时按精确脚本路径/PID结束，既有报告保留，相关本次job标记中断；没有批量停止其他Python或服务。旧重试脚本未及时输出编排状态，未将其作为成功依据，根因未确证。

恢复脚本仅为本次数据更新：跳过消息数相同且发布文件有效的单日报告，每个缺失日期独立保存结果，输入分块预算30000字符、单次输出16384 token、四个日期并发，每次网络调用一次尝试；所有正文/引用/完整性校验沿用生产逻辑，生产默认参数未改。手动批次期间暂时暂停自动采集、日报和历史巡检，恢复结果见终验。


## 媒体协议与正文保护

- 原生3/34/43/47的协议XML被unknown正文透传，聚合检查发现约240万字符媒体协议。初版只按原生类型识别，审查复现unknown转写、XML内/尾随正文和属性会被覆盖。已补红测试修复：仅确认纯协议、数字/hash字段格式时才规范；caption/desc/transcript等正文、tail、未验证字段保留。FTS测试先注册group、证实旧词可搜，再直接FTS MATCH验证旧词删除/新占位加入。
- 最终216项回归通过（105.15秒），`media-final-all.xml/.log`；含25个新媒体测试，覆盖原生高位类型、来源/指纹/定位边界、有效正文保护、幂等与FTS更新。独立复审无重要问题。更早的69/74/81及135项为迭代/分组记录，不另加总为最终216项之外的新测试。
- 备份`D:\Cache\QQDigest-Refresh-20261201\before-media-normalization.sqlite`。初版实际规范1541条，后按最终规则从该备份恢复551条，只留下990条纯协议表示；微信正文2808786→1297855字符。最终全表身份哈希与备份相等，所有其他正文（含QQ、普通文本、保护的XML可见文字）与备份逐项一致。脱敏证明`media-guard-live.json`，初版`media-normalization-live.json`仅作迭代历史。
- 在替换旧桌面程序时终止准确路径的旧Digest进程及其自动日报job；已发布报告保留，1个未完成自动AI调用记unknown。未停止或重启微信、QQ、原生中转、源采集或Codex。手动批次继续使用原Cockpit、600秒单次等待和全部引用/发布校验；生产默认180秒未改。

- 正式桌面目录`D:\Apps\QQDigestDesktop-2026-12-01-MediaGuard-Release`，后端标识`2026-12-01-source-health-media-guard`。EXE SHA256 `5B963E61E5D89E20526F8C1184F7ED5E6959A2FC6E252E1738D170EA4BF4572D`。桌面快捷方式保留已有企鹅图标并切换至此路径；安装版healthz、鉴权群聊页及来源状态接口均200，QQ/微信均ok、issues=0。脱敏证明`media-guard-packaged-check.json`。
- 未启用的中间`D:\Apps\QQDigestDesktop-2026-12-01-MediaFix-Release`通过现有ReleaseRegistry.clean核对绝对目录、清单、运行占用、保护版本及数据路径后清理；正式MediaGuard和既有回退目录未清理。

## 分段恢复方式

延长等待后的批次仍出现 JSON 和引用校验失败，并在执行中断后留下未完成记录。恢复时使用实际归档和报告指纹重算缺失日期，只整理这些日期。每段约 10500 字符，单独保存通过现有结构和引用校验的结果。全部分段通过才发布当天报告。汇编按时间顺序保留已校验条目并合并完全相同的内容，报告标注分段结论对应当时的讨论，尚未进行跨段语义归并。

这次仅在本地补跑脚本使用分段汇编。生产默认生成流程继续使用现有策略，整体条数与篇幅如何调整见设计文档。

## 2026-12-02 补跑终验

- 核验范围沿用 12 月 1 日的原始任务。16 个范围全部覆盖。共核验本轮生成或更新的 49 份报告，其中 QQ 39 份、微信 10 份。报告文件与 JSON 全部可读，6010 个报告内去重引用均匹配同群原消息。微信报告输入指纹与本轮归档一致，无待补日期。此检查验证日期和引用的对应关系，重要事项召回仍需人工标注样本评估。
- 最后一批补齐 8 个缺失日期，其中微信 7 个、QQ 1 个。共保存并校验 205 个分段。执行中断后复用已通过的分段，对上游 503 等失败作有限重试。8 份日报正文与 JSON 均标注按时段整理，跨段更正可通过后续段落与原消息查看。
- 自动采集、自动日报、历史巡检均从临时暂停恢复到原有开启状态，已查询真实设置确认。最新桌面后端和鉴权来源接口正常，QQ 与微信两来源均健康。
- 脱敏结果位于本轮缓存根目录的 `report-validation.json`、`checkpoint-refresh-status.json`、`feature-schedule-restored.json`。带实际报告分段数据的缓存及备份仅保留在本地受限目录，未纳入版本库。
