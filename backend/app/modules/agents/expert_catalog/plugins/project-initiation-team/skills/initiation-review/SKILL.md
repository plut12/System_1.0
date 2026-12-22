---
name: initiation-review
display_name: 申报论证与批复核对
display_name_en: Proposal and Approval Review
description: Review an application against its call or compare an approved mandate with its research plan.
description_zh: 从申报指南和已有成果拟申报要点，或按生效批复核对任务书与开题方案，分别列出拟议事项和已批准承诺。
description_en: Review an application against its call or compare an approved mandate with its research plan.
version: "1.0.2"
author: 海工项目组
---

# 申报论证与批复核对

## 选择一条流程

- application 面向未批复的申报。R01 提取选题和硬约束，R02 依据问题核实引文，R03 汇编响应，R12 查前期依据及超范围表述。交申报要点、条款响应和待补表。没有批复不派生已批准数。
- opening 可独立启动。R04 以生效批复为准，可对照给定的申报稿。R05 逐项提出验证安排。R12 核对任务书及开题摘录。没有申报原文时只说明批准内容，不猜调整幅度。
- joint 仅在用户要求联审两阶段且材料具备时使用。按 R01、R02、R03、R04、R05 顺序处理，R12 对照申报、批复和开题意见。缺生效批复时保留可做的申报工作，在交接单中注明暂停位置。

关键指标保留原词、比较符、数值、单位、对象、截止日和责任依据。经费上限与批准总额分开。不得用申报承诺推定批准结果。输出待负责人确认的任务书与开题联审稿，列明拟用方法、未核条件和下一阶段需带的确认版。

## 汇总前回查原文

申报或联合论证时，把原文的数量按“已有资源及授权范围、已试编或已完成、指南门槛、拟交付、已批复”逐项与出处配对。已有资源与已完成量须分别列数，不能合并。未批复只记状态，不要求申报时交批复。开题分支只核用户给定范围。

分工用一句话列明业务角色和所核事项。申报时按“指南门槛、已授权、已试做、拟报量、是否获批”逐项列值与原文位置，再核数量关系。不要照抄成员可能有误的比较。修改时保留未受影响的正确项。只要 Markdown 时保存后直接审阅，不做二次导出。

## 执行约束

从 references/workflows.json 选一个流程，一批提交 jobs。替换 member_key，给 context 填有出处的最小原文。保留 id、task、required 和直接依赖 after。只转交本批直接前序意见，关键原文须另附。每批最多 6 步，并行 2 步，每步至多 4 个依赖，单次运行最多 12 步。task 上限 2,000 字符，context 上限 6,000。成员无工具，不能自行读文件、计算或导出。

核对 step_key、status 和 output。失败保留已完成步骤，按允许的重试处理，不绕过依赖，取消后停止。摘录不足或冲突时暂停相关结论，列补证对象。按 references/checklist.md 复核，以 templates/output.md 整理，不把短评当全文审校。
