---
name: edition-collation
display_name: 条号映射与异文校勘
display_name_en: Article Mapping and Variant Readings
description: 按版本与篇章建立条号对应关系，区分移位改号、正文异文、疑字及交叉引用问题。
description_zh: 按版本与篇章建立条号对应关系，区分移位改号、正文异文、疑字及交叉引用问题。
description_en: Map article numbers across editions and distinguish relocation, textual differences, uncertain readings and reference errors.
version: "1.0.1"
author: Haigong
examples:
  - 请为这版旧馆章程建立章节树和术语出处卡，单列扫描件中的疑字。
  - 请对比两版公开章程，区分条号重排、文字改动、拆分和合并，保留双方原页。
---

# 条号映射与异文校勘

1. 按版本、页码、原条号和短引登记本次所见条文，区分有文字、有页图和有完整上下文。保留原编号与检索编号，按篇、章、节、条、款分层。
2. 术语卡保留原词形、定义所在条款、页段与上下文。只有提及而未定义时标记“仅见用例”。同词多义逐义列出。
3. 在比对副本上暂时忽略编号、空格与换行，用条题、关键短语、前后段落查找对应候选。保持底本文字不变。逐字核对候选，保留标点、数字与否定词上的变化。
4. 对应关系有据时分列重编号和正文改动，拆分合并保留所有编号。仅一方可见时标明“所给范围未找到对应条”，新增或删除须有覆盖原位置的连续材料或可靠校记，移位须能回查两处对应文字。不能将候选解释当成已证事实。
5. 按版本分别定位引文所在条、该版实际指向条和所指内容。条号存在但对象改变时标疑似错指，并列实际目标和建议目标。目标节选未见只说明未能核对应目标，不否认引文本身可见。
6. 字形无法确认时标“〔待校〕”，附版本、原页和行次。文字转录和影印页不符时分别列示。交付前用映射表逐项复核缺项，已照录的条文只能标具体未核部分，缺图不等于缺文。

可查 [校勘检查表](references/checklist.md) 和 [对读模板](templates/output.md)。海工包内资源路径为 `skills/edition-collation/references/checklist.md` 和 `skills/edition-collation/templates/output.md`。模板缺失时仍须交付版本与原页的成对定位。
