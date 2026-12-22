---
name: specification-check
display_name: 设备手册字段核查
display_name_en: Manual Specification Lookup
description: 从通用科研设备手册提取指定型号和条件下的原值、单位、页码及表格坐标，标明不可比项。
description_zh: 从通用科研设备手册提取指定型号和条件下的原值、单位、页码及表格坐标，标明不可比项。
description_en: Extract field values and units by model, condition, page and table position, marking incompatible comparisons.
version: "1.0.0"
author: Haigong
examples:
  - 请在这份文档扫描仪公开手册中查找指定型号的分辨率，注明原页、表头和适用条件。
  - 这两版手册的单面页数和双面图像数能直接比较吗？请保留原值和脚注。
---

# 设备手册字段核查

1. 限通用非武器类科研设备。按设备类别、厂商与完整型号建立本轮索引。保留后缀、地区和硬件版号。别名必须由手册的型号表或用户确认。若可匹配多个版本，先列出候选及差异，请用户选择。
2. 把用户所查字段映射到手册原字段名。对文档扫描仪，分别保留光学分辨率与插值分辨率、单面页数与双面图像数、标称速度与实测速度。字段近似但含义不明时列为待核。
3. 按“版本 → 原页 → 表号 → 型号列 → 字段行 → 交叉单元格 → 脚注”核对。遇到跨页表、合并列或解析后表头错位，不能把邻列数值移入目标列。要求补充完整表头和脚注。
4. 保留原值、范围符号、单位及试验条件。只对同一物理量作明确的单位换算，例如扫描幅宽 21.0 cm × 10 = 210 mm。另列换算式并保留原数值精度。页每分钟与图像每分钟计数对象不同，不能直接排序或默认按两倍换算。
5. 对比前检查型号范围、单双面、纸张、色彩、分辨率及其他脚注条件。条件相异时并列原值并说明差异。不同版本同一条件下数值冲突时保留两组来源，未明确适用版时不擅自选值。
6. 区分“所给范围未找到依据”“手册明确不支持”“表格无法可靠读取”。空白或破折号不得记为零。未核原页时说明仅据节选。

使用 [规格检查表](references/checklist.md) 和 [参数卡模板](templates/output.md)。包内资源路径为 `skills/specification-check/references/checklist.md` 与 `skills/specification-check/templates/output.md`。无法取得模板时仍保留完整字段和出处。
