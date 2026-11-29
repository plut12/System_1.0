# 文稿 AST

根字段为 title、introduction、sections。sections 的每项有 heading 和非空 blocks。

- 段落：`{"type":"paragraph","text":"正文"}`。
- 列表：`{"type":"list","items":["条目"]}`。
- 表格：`{"type":"table","columns":["表头"],"rows":[["单元格"]]}`。各行列数必须一致。

可以只使用段落；不要为满足格式而虚构表格数据。字段、大小和节点限制以运行时 JSON Schema 为准。
