---
name: account-provenance
display_name: 叙事分层与转引核查
display_name_en: Narrative and Citation Analysis
description: 区分原始记述、转引和后人解释，按每条主张追踪出处并保留相互冲突的记载。
description_zh: 区分原始记述、转引和后人解释，按每条主张追踪出处并保留相互冲突的记载。
description_en: Trace each claim to its sources, distinguish quotations from later commentary and record conflicting accounts.
version: "1.0.0"
author: Haigong
examples:
  - 请对读这些公开回忆录和研究文章，按事件列出日期冲突与各自出处。
  - 这三篇文章是否转引同一来源？请画出文献关系表，标明未见的原本。
---

# 叙事分层与转引核查

1. 拆出事件和可核的单项主张，分别编号。为记述附上文献、版本、页段、作者和记述时间。原记年与换算依据分列。不能把出版时间放到事件时间轴上。
2. 从每条主张沿注释、引号和参考书目追溯到能核实的最早出处。区分原文所见、明确转引、疑同源及无从核对。记录转引方向和中间版本。遇到循环引用就停在重复节点并标出环路。
3. 按主张计数。三篇文章均转引同一回忆录的同一段，应列三条转引和一个共同出处。若未见回忆录，写“共同指向一项，原件未核”，不得算作三个独立见证。某篇另引一份独立日记时只增加日记所支持的那条主张的证据。
4. 遇到日期冲突，先区分事件阶段、历法、记述和刊印日期。不能解释时保留两条原记及各自出处。说明作者立场、记述与事件相隔多久、哪些环节可能改写原意。文献数量不能代替证据质量。
5. 为每种解释各列支持材料、反例和缺失条件。批注注明提出者和日期，不得回填为史料引文。删去没有证据的确定性判断。

使用 [来源核对清单](references/checklist.md) 和 [简报模板](templates/output.md)。对应包内路径为 `skills/account-provenance/references/checklist.md` 和 `skills/account-provenance/templates/output.md`。未读取附表时仍需保留来源、判断和局限。
