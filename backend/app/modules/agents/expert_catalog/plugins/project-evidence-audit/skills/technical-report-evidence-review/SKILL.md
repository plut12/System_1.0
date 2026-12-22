---
name: technical-report-evidence-review
display_name: 技术报告证据核对
display_name_en: Technical Report Evidence Review
description: 逐条核对技术报告的结论与附件证据，交付可追溯的 Markdown 核对报告。
description_zh: 逐条核对技术报告的结论与附件证据，交付可追溯的 Markdown 核对报告。
description_en: Check the conclusions in a technical report against the attachments and produce a traceable Markdown review.
version: "1.0.1"
author: Haigong
---

# 技术报告证据核对

以用户本轮选择的报告为事实输入。按需使用 `read_package_resource` 读取 `references/evidence-checklist.md` 与 `templates/review.md`。通过 `read_file` 阅读报告。对长文按返回的偏移继续，标明已查范围。

逐条区分报告原文、核对发现、推断和缺失证据。标明稿件和证据各自的版本、页码、节标题、行列或段落。提供的是汇编摘录时，把已核摘录、未提供的原件内容和实际未读材料分列。无外部检索时据实说明。

将最终核对报告用 `save_markdown` 保存为新文件。完成清单后，用 `reflect` 引用该 Markdown 文件 ID 进行独立交付检查。返回简短的交付说明，列明尚待核实的关键问题。
