"""验证回答结构计数对 Markdown、空行和短文本的处理，并检查输出不包含原文。

统计正文结构时排除代码与 Markdown 链接。
"""
from app.services.answer_metrics import measure_answer


# 验证仅统计回答结构，避免将私有正文写入指标。
def test_structure_is_counted_without_exporting_private_text():
    text = '# 结论\n\n敏感正文[1][1]。\n\n- 步骤一\n- 步骤二\n\n```python\n# code\n[2]\n```\n[3](https://example.org)'
    value = measure_answer(text, finish_reason='length')
    assert value['characters'] == len(text)
    assert value['headings'] == 1 and value['list_items'] == 2
    assert value['citation_markers'] == 1 and value['output_limit_reached']
    assert all(isinstance(item, (int, bool)) for item in value.values())


# 验证空回答与简短回答不会仅因长度被判为低质量。
def test_empty_and_brief_answers_are_not_marked_low_quality():
    empty = measure_answer('')
    assert empty['characters'] == empty['paragraphs'] == empty['citation_markers'] == 0
    brief = measure_answer('你好。', finish_reason='stop')
    assert brief['paragraphs'] == 1 and not brief['output_limit_reached']
    assert 'quality_score' not in brief


# 验证连续空行不会被误识别为跨行列表或标题。
def test_many_blank_lines_do_not_become_cross_line_list_or_heading():
    value = measure_answer('\n' * 10000 + '-\n正文\n#\n正文\n  - 真正列表')
    assert value['list_items'] == 1 and value['headings'] == 0
