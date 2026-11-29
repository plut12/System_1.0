"""解析模型返回的文稿数据，将兼容格式转换为标准结构供后续严格校验。"""
import json
import re


# 构造 JSON 对象时拒绝重复键，避免同名字段覆盖导致校验与显示含义不同。
def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate_key')
        result[key] = value
    return result


# 拒绝 JSON 中非标准的 NaN/Infinity 常量，确保后续数据可严格序列化。
def _constant(_):
    raise ValueError('non_finite_number')


# 有界解析模型 JSON，识别允许的外层包装并返回规范化记录；不以截断文本冒充完整结果。
def decode(text):
    value = text.strip().lstrip('\ufeff')
    changes = []
    fenced = re.fullmatch(r'```(?:json)?\s*\n(.*?)\n?```', value, re.S | re.I)
    if fenced:
        value = fenced.group(1).strip()
        changes.append('json_fence')
    decoder = json.JSONDecoder(object_pairs_hook=_pairs, parse_constant=_constant)
    try:
        result = decoder.decode(value)
    except ValueError:
        start = value.find('{')
        # 根文档截断或无效时直接拒绝，避免从中挑出看似有效的嵌套对象。
        if not 0 < start <= 300 or any(c in value[:start] for c in '[{'):
            raise
        result, end = decoder.raw_decode(value, start)
        suffix = value[end:].strip()
        if len(suffix) > 300 or any(c in suffix for c in '[{'):
            raise ValueError('multiple_or_incomplete_objects')
        changes.append('json_explanation')
    if not isinstance(result, dict):
        raise ValueError('object_required')
    return result, changes


# 兼容已知文稿输出变体并记录转换项，未知结构仍交由强类型契约拒绝。
def normalize(stage, value):
    changes = []
    if stage == 'planning' and isinstance(value.get('sections'), list):
        sections = []
        for entry in value['sections']:
            if not isinstance(entry, dict):
                sections.append(entry)
                continue
            headings = [key for key in ('heading', 'title', 'name', 'section') if key in entry]
            details = set(entry) - set(headings)
            allowed = {'points', 'key_points', 'purpose', 'content', 'summary', 'outline'}
            if len(headings) != 1 or details - allowed or not isinstance(entry[headings[0]], str):
                sections.append(entry)
                continue
            parts = []
            for key, detail in entry.items():
                if key in headings:
                    continue
                if isinstance(detail, str):
                    parts.append(detail)
                elif isinstance(detail, list) and all(isinstance(item, str) for item in detail):
                    parts.extend(detail)
                else:
                    break
            else:
                sections.append(entry[headings[0]] + ('：' + '；'.join(parts) if parts else ''))
                changes.append('outline_section_object')
                continue
            sections.append(entry)
        value = {**value, 'sections': sections}
    if stage == 'reviewing' and 'document' not in value and 'sections' in value and 'title' in value:
        value = {'notes': [], 'document': value}
        changes.append('review_document_envelope')
    document = value.get('document') if stage == 'reviewing' else value if stage == 'drafting' else None
    if isinstance(document, dict) and isinstance(document.get('sections'), list):
        for section in document['sections']:
            if not isinstance(section, dict):
                continue
            if 'title' in section and 'heading' not in section:
                section['heading'] = section.pop('title')
                changes.append('section_title')
            if 'content' in section and 'blocks' not in section:
                content = section['content']
                if isinstance(content, str) or (isinstance(content, list) and content and all(isinstance(item, str) for item in content)):
                    section['blocks'] = [{'type': 'paragraph', 'text': item} for item in ([content] if isinstance(content, str) else content)]
                    del section['content']
                    changes.append('section_content_paragraphs')
    return value, sorted(set(changes))
