"""统计回答中的文本长度和 Markdown 结构，供系统量化回答的篇幅与组成。

计数只描述文本结构，不能评判语义质量和事实准确性。
"""
import re


def measure_answer(content: str, *, finish_reason: str | None = None) -> dict:
    """仅返回限定范围的数值元数据，不导出问题或回答片段。"""
    prose = re.sub(r'```[^\n]*\n.*?(?:```|\Z)', '', content, flags=re.S)
    return {
        'version': 1,
        'characters': len(content),
        'non_whitespace_characters': len(re.sub(r'\s', '', content)),
        'paragraphs': len([part for part in re.split(r'\n\s*\n', prose) if part.strip()]),
        'headings': len(re.findall(r'^ {0,3}#{1,6}[ \t]+\S', prose, flags=re.M)),
        'list_items': len(re.findall(r'^[ \t]*(?:[-+*]|\d+[.)、])[ \t]+\S', prose, flags=re.M)),
        'citation_markers': len(set(re.findall(r'(?<!!)\[(\d{1,3})\](?!\()', prose))),
        'output_limit_reached': finish_reason in ('length', 'limit'),
    }
