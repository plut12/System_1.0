---
name: analysis-protocol
display_name: 实验记录与合格率复算
display_name_en: "Experiment Logging and Rate Recalculation"
description: "冻结样本和指标定义，核对汇总计数与分母，记录合格率、缺失情况和可复核的计算过程。"
description_zh: "冻结样本和指标定义，核对汇总计数与分母，记录合格率、缺失情况和可复核的计算过程。"
description_en: "Freeze definitions, reconcile reported counts, and document rates, missingness and reproducible calculations."
version: 1.0.0
author: 海工项目组
examples:
  - "请根据确认的方案拟实验记录表，列出分组、缺失值、排除规则和复算步骤。"
  - "请用给定汇总表复核有效样本合格率，列出原值、来源行列和分母选择依据。"
---

# 实验记录与合格率复算

1. 建立实验编号与方案版本，记录比较条件、观察时间、计量单位、样本划分和主要指标。对于各组或各阶段，分别核对原始数、去重数、排除项与最终样本数。不能从缺测总数推断缺测原因。
2. 复算合格率时确认汇总表中的总数、缺测数和已判合格数来自同一范围，三者均须为非负整数。缺测数不得超过总数，合格数不得超过非缺测数。存在其他排除项或重叠时，先取得核对后的同口径计数，不把重复或不适用项冒充缺测。
3. 仅统计有效样本时，分母为总数减缺测数。按全体样本统计时，分母为总数。未确定口径时询问或分列两种假设，不擅自选定。分母为零时注明无法计算，不能填 0%。
4. 若宿主提供 research_rate，传入 total、missing、qualified 三个计数，denominator 按约定取 valid 或 all，source 填写 1 至 200 字的表名、版本与行列定位。仅使用实际返回的结果。不得用示例、猜测或隐去缺测的数据调用。来源定位不清时先补证。
5. 保留算式“合格数 ÷ 约定分母 × 100%”、输入、结果和单位，说明结果只验证汇总计数间的算术关系。无工具或调用失败时列出算式并标“待人工复算”，不能声称工具核验成功。比较前核对组别、时间窗和指标方向，超出证据的推断列为待验证。

## 随附资源

按需查阅 [核对清单](references/checklist.md)，用 [交付模板](templates/output.md) 中与本次任务有关的部分。宿主按包根目录定位时，从资源索引选取 `skills/analysis-protocol/` 下的相应路径。示例与占位符不能充当用户材料。
