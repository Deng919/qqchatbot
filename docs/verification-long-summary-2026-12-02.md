# 2026-12-02 长摘要验证

- 新增的三项核心测试先失败，分别复现整份内容超单次预算、公告补查入口缺失和可解析的截断 JSON 被当作完成。实现后摘要、分段及 AI 客户端 59 项通过，包含现有用量核算。
- 摘要、AI 客户端、手动生成、自动流水线、报告、阅读、历史修订和补看首轮回归 177 项通过。最终加入原消息与桌面、截断复查和短消息预算验证，共 194 项通过（90.78 秒）。JUnit 记录为本轮缓存中的 final.xml。首轮命令使用 `D:\CodexTools\python\Scripts\python.exe -m pytest tests/test_summary_chunking.py tests/test_summary.py tests/test_ai_client.py tests/test_summary_reading.py tests/test_manual_summary.py tests/test_pipeline.py tests/test_reports.py tests/test_report_revisions.py tests/test_catchup.py -q -o addopts=`。
- 独立 Chrome 通过实际生成、发布与归档流程核对两段中的 27 条通知与 27 条候选。1280 和 390 宽度，键盘展开、收起、最后一条正文和原消息均通过，页面无脚本异常。合成截图见 `D:\Cache\QQDigest-LongSummary-20261202\browser-02231b64`。
- 使用当前 Cockpit 处理两条合成报名通知，首次时间、更新时间及同一报名入口均保留，引用分别匹配各自合成原消息。没有用真实群聊天测试新策略。
- 两次独立审查代理初始化因 MyCortex 握手超时失败。主线程复查了分段、引用隔离、长度截断与报告发布的接口。自动测试和实际 Cockpit 样本只证明所测情形，仍需人工标注群聊样本评估整体召回。
- 安装版路径为 `D:\Apps\QQDigestDesktop-2026-12-02-LongSummary-Release\QQDigestDesktop.exe`，SHA256 为 `94763969DD4A05BC599E345996568A0E7E77CCBBFA8F63AB8C0CC511E94CD2F1`。实测后端 `2026-12-02-long-summary`、摘要页和来源健康接口 200，打包模板含通知与展开功能。桌面快捷方式指向新路径，图标路径保留。发现微信归档进程已退出，采用原配置恢复并实测新心跳，QQ 与微信来源均为 ok。
