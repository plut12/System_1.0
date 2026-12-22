---
name: midterm-review
display_name: 阶段进度核对与整改跟踪
display_name_en: Interim Progress and Corrective Actions
description: Compare interim records with the effective baseline and study plan at the reporting cutoff.
description_zh: 按确认基线、开题方案、阶段记录和截止日核对中期进度，汇总指标差距、变更状态和整改依据。
description_en: Compare interim records with the effective baseline and study plan at the reporting cutoff.
version: "1.0.2"
author: 海工项目组
---

# 阶段进度核对与整改跟踪

## 中期检查流程 midterm

1. 将当期任务书和变更依据交 R04 核基线，将阶段原始记录交 R06 核事项。两人独立列出依据和日期。R05 接收 R04 结果，再检查开题口径。
2. R07 依据 R04、R05 结果和负责人提供的核定统计表对读指标。R08 接收 R04、R06、R07 结果，形成里程碑摘要。R12 接收这三份结果及 R08 意见，逐项判断偏差。各步所需原句和表格位置随 context 单独提供。
3. 若 R07 失败，R08 与 R12 不得绕过该依赖。若 R07 成功返回缺证，依赖步骤只能报告缺口及影响范围，不能据此认定达标。保留已完成步骤和核对位置，待取得可用结果后继续。
4. 分开列本期新增、累计和期后事项，说明成果唯一标识和去重规则。调整目标按生效区间列示，保留历史报告采用的旧值。整改表列问题、证据、影响、建议、负责人及日期依据，缺失项交项目负责人确认。

以进度对照和整改表交接给后续环节。未确认变更不能改写基线。没有里程碑权重或经核定的整体完成率时只列单项进度。

## 汇总前回查原文

按统计表逐项列“上期累计、本期新增、截至本期累计、目标及缺口、期后另计”，每个数紧挨时间标签、单位和原文位置。已确认同口径就沿用。未获批准不等于已否决，申请不替代生效目标。不能把累计写作本期，不能用期后数填补截止日缺口。

先用一句话交代实际成员各自核了什么。把每个期间紧挨其数值写在同一行。已明确未获批的申请只记为未生效，不能将批件列入缺件或整改要求。整改应针对已证实的进度偏差，建议与现有义务分列。

## 执行约束

从 references/workflows.json 选一个流程，一批提交 jobs。替换 member_key，给 context 填有出处的最小原文。保留 id、task、required 和直接依赖 after。只转交本批直接前序意见，关键原文须另附。每批最多 6 步，并行 2 步，每步至多 4 个依赖，单次运行最多 12 步。task 上限 2,000 字符，context 上限 6,000。成员无工具，不能自行读文件、计算或导出。

核对 step_key、status 和 output。失败保留已完成步骤，按允许的重试处理，不绕过依赖，取消后停止。摘录不足或冲突时暂停相关结论，列补证对象。按 references/checklist.md 复核，以 templates/output.md 整理，不把短评当全文审校。
