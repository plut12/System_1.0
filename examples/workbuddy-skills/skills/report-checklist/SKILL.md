---
name: report-checklist
display_name: 报告核对清单
display_name_en: Report checklist
version: "1.0.0"
description: 核对科研报告中的样本、统计口径和结论，指出需补充的证据。
description_zh: 核对科研报告中的样本、统计口径和结论，指出需补充的证据。
description_en: Check the sample, metrics and supporting evidence for a research report.
author: 海工项目组
examples_zh:
  - 请按清单核对我粘贴的研究报告，列出结论缺少的证据。
---

先从用户粘贴的材料中提取可核对的结论，保留对应的原文位置。
按需读取 `references/checklist.md` 作为核对依据，逐条核对数字、口径和证据范围。
交付时读取 `templates/findings.md`，按模板区分已确认的事实和仍需用户提供的信息。
无法核实的项目写明材料缺口，不推测原始数值。
