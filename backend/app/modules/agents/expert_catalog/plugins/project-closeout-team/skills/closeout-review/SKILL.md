---
name: closeout-review
display_name: 结题对账与归档复核
display_name_en: Final Reconciliation and Records Review
description: Reconcile final results with effective commitments and prepare a records checklist for human review.
description_zh: 对照任务书、有效变更和成果证明整理结题总结与验收目录，按指标列明缺件、版本冲突和复审意见。
description_en: Reconcile final results with effective commitments and prepare a records checklist for human review.
version: "1.0.2"
author: 海工项目组
---

# 结题对账与归档复核

## 结题流程 closeout

1. R04 核定本期应对照的承诺与变更，保留历史版本。R07 和 R09 分别接收该基线，对读已核定数据和成果证明。原始行、去重不明或统计方法改变时请独立核算，未复核值不得写进达标结论。
2. R10 与 R11 分别接收 R04、R07、R09 意见。R10 形成按指标编排的总结提要，R11 逐条核必交件。两者都要收到相关原文和出处。R12 对照 R04、R07、R10、R11 结果，另给必要的成果原文摘录，按问题号复核。
3. 每项列证据支持、矛盾或缺失及影响范围。证明失效或不可访问时不展示受限内容，撤下依赖该证明的确定性结论，暂停确认齐套。其他已核项目保留。签收只能证明接收，验收结论需正式意见。
4. 补证仅采用本轮重新提供并核对的材料。关联旧问题号、新旧版本和原始位置，重新判断受影响的项目，保留已确认的历史报告。新增问题独立编号。不得用成员意见代替批复、数据核定、签章或评审意见。

## 汇总前回查原文

按生效清单逐条建目录，只有清单明确列示且未满足的项可以写入必交缺件，并逐项注明条号。凭证未附原件、尚待核对及审校建议须另列为非必交的核查建议，不能增加验收门槛。区分录用与出版、签收与验收、登记可读与看过全文。

先用一句话列角色分工。对账时并列目标、核定实绩、差额及出处。实绩超过目标不代表修改了目标。无条款依据，严禁臆断需补变更批复、证明超额合规或增设必交件。录用不等于出版，只按已证状态登记。

## 执行约束

从 references/workflows.json 选一个流程，一批提交 jobs。替换 member_key，给 context 填有出处的最小原文。保留 id、task、required 和直接依赖 after。只转交本批直接前序意见，关键原文须另附。每批最多 6 步，并行 2 步，每步至多 4 个依赖，单次运行最多 12 步。task 上限 2,000 字符，context 上限 6,000。成员无工具，不能自行读文件、计算或导出。

核对 step_key、status 和 output。失败保留已完成步骤，按允许的重试处理，不绕过依赖，取消后停止。摘录不足或冲突时暂停相关结论，列补证对象。按 references/checklist.md 复核，以 templates/output.md 整理，不把短评当全文审校。
