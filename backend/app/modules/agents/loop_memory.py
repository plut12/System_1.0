"""从持久动作重建证据和当前草稿，避免滑动窗口遗忘已完成工作。"""
from urllib.parse import urlsplit, urlunsplit


# 规范化同一来源地址的协议和主机，保留路径语义；地址仅作引用，不在这里发起网络请求。
def source_key(value):
    try:
        if len(value) > 2048:
            return ''
        parts = urlsplit(value.strip())
    except ValueError:
        return ''
    if parts.scheme not in {'http', 'https'} or not parts.hostname:
        return ''
    return urlunsplit(('https', parts.netloc.lower(), parts.path.rstrip('/'), parts.query, ''))


# 证据来自真实成功动作；旧版 arXiv 无关结果、失败及模型自行声明均不能进入证据账本。
def durable_context(actions, *, literature=False):
    evidence, draft, review, parts, latest_document = {}, None, None, [], None
    material_notes, material_sources = [], []
    document_count = 0
    file_reads = {}
    for row in actions:
        if row.status != 'completed':
            continue
        from app.modules.agents.material_memory import attachment_entry
        material = attachment_entry(row)
        if material:
            material_sources.append({key: value for key, value in material.items() if key not in {'excerpt', 'quote', 'summary'}})
            if material.get('interpretation'):
                material_notes.append({**material_sources[-1], 'quote': material['quote'][:300]})
        if row.name == 'web_search':
            result = row.result
            if result.get('source') == 'arxiv' and result.get('query_version', 1) < 2:
                continue
            for entry in result.get('items', []):
                key = source_key(str(entry.get('url') or ''))
                if not key or not entry.get('title'):
                    continue
                # 后续相同来源不会抹掉首次完整摘要；在账本中保留真实动作出处。
                summary = str(entry.get('summary') or '')
                limit = 2000 if literature else 650
                if key not in evidence or len(summary) > len(evidence[key]['summary']):
                    evidence[key] = {'action_id': str(row.id), 'source': result.get('source'),
                        'title': str(entry['title'])[:500], 'url': str(entry['url']),
                        'summary': summary[:limit], 'published': entry.get('published')}
                    if literature:
                        evidence[key]['summary_truncated'] = len(summary) > limit
        elif row.name == 'save_markdown' and row.result.get('file'):
            content = row.arguments.get('content', '')
            draft = {'action_id': str(row.id), 'file': row.result['file'], 'content': content[:24000],
                     'truncated': len(content) > 24000}
        elif row.name in {'write_document_section', 'assemble_document'} and row.result.get('file'):
            saved = {'action_id': str(row.id), 'file': row.result['file'],
                'title': row.arguments.get('title', ''), 'sha256': row.result.get('sha256'),
                'characters': row.result.get('characters', 0)}
            document_count += 1
            latest_document = {**saved, 'kind': row.name,
                               'needs_assembly': row.name != 'assemble_document' and document_count > 1}
            if row.name == 'write_document_section':
                parts.append(saved)
            else:
                draft = saved
        elif row.kind == 'reflect':
            review = {'action_id': str(row.id), 'passed': row.result.get('passed'),
                      'findings': row.result.get('findings', []), 'next_action': row.result.get('next_action')}
        elif row.name == 'read_file':
            result = row.result
            file_id = result.get('file_id') or row.arguments.get('file_id')
            offset, total = result.get('offset'), result.get('total_characters')
            content = result.get('content')
            if (not file_id or type(offset) is not int or type(total) is not int
                    or not isinstance(content, str) or not 0 <= offset < total):
                continue
            saved = file_reads.get(str(file_id))
            if not saved or saved['sha256'] != result.get('sha256') or saved['total_characters'] != total:
                saved = file_reads[str(file_id)] = {'file_id': str(file_id), 'name': result.get('name', ''),
                    'sha256': result.get('sha256'), 'total_characters': total, 'ranges': [], 'read_count': 0}
            saved['read_count'] += 1
            ranges = sorted([*saved['ranges'], [offset, min(total, offset + len(content))]])
            merged = []
            for start, end in ranges:
                if merged and start <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], end)
                else:
                    merged.append([start, end])
            saved['ranges'] = merged
            saved['covered_characters'] = sum(end - start for start, end in merged)
            saved['next_unread_offset'] = merged[0][1] if merged[0][0] == 0 else 0
            saved['complete'] = saved['next_unread_offset'] >= total
    # 优先保留当前草稿引用的条目；上限独立于近期观察窗口。
    cited = (draft or {}).get('content', '')
    sources = sorted(evidence.values(), key=lambda entry: entry['url'] not in cited)
    # 文献挖掘需先覆盖后几次的近邻检索，再由上下文构造器按批次抽取。
    return {'evidence': sources[:64 if literature else 40], 'evidence_total': len(sources), 'working_draft': draft,
            'last_review': review, 'document_parts': parts, 'latest_document': latest_document,
            'file_read_progress': list(file_reads.values()), 'material_sources': material_sources, 'material_notes': material_notes}
