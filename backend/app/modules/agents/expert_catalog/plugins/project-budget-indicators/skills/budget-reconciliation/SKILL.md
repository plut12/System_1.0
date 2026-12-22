---
name: budget-reconciliation
display_name: 项目预算复算与勾稽
display_name_en: Budget reconciliation with evidence
description: "按预算制度和金额阶段复算人民币收支依据、合计和差额。"
description_zh: "按预算制度和金额阶段复算人民币收支依据、合计和差额。"
description_en: "Budget reconciliation with evidence"
version: "1.0.0"
author: 海工项目组
---

# 项目预算复算与勾稽

## 使用方法

根据当期文件区分预算制、包干制及待确认制度。预算制逐项列同一阶段的币种、金额、单位、所属任务和凭据，报价与已批金额分别成表。包干制按当期要求提供资源依据和适用要求。原文件只有批复合计时，分项列为待核或内部测算。

宿主开放 project_budget 时用可确认的行填报内部复算，每行同时填单位、数值及文件位置，合计和上限仅在有依据时传入。保留工具返回的元、合计、同口径差额、不满足上限的状态与依据。资料缺少报价或分项时，用已知小计并列待补事项。申请额和批准额需分别复算。

参照 [经费表](templates/budget.md)。
