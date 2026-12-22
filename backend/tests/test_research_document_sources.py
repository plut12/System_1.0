"""科研文稿的来源元数据、章节顺序及组稿前的授权复核。"""
import io
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from docx import Document
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.modules.agents import document_workspace as documents
from app.modules.agents.material_memory import attachment_entry


def test_mixed_references_keep_offsets_versions_and_safe_web_links():
    attachment = attachment_entry(SimpleNamespace(
        id=uuid4(), status='completed', name='read_file',
        result={'file_id': str(uuid4()), 'name': '记录[初稿]\n## 插入标题.txt', 'offset': 93,
                'content': '未公开记录', 'sha256': 'a' * 64}))
    note = attachment_entry(SimpleNamespace(
        id=uuid4(), status='completed', name='record_material_note',
        result={'material_note': {'title': attachment['title'], 'sha256': attachment['sha256'],
                                  'quote': '记录', 'finding': '未核实解读', 'offset': 96, 'end_offset': 98}}))
    knowledge = {'source': 'knowledge', 'title': '任务书', 'number': 7, 'page': 4,
                 'locator': '第二节\n<例>', 'chunk_id': str(uuid4()), 'document_version': 3,
                 'excerpt': '只供核对的摘录'}
    url = 'https://example.org/a(b)?x=1&y=%20'
    web = documents.source_entries([SimpleNamespace(
        id=uuid4(), status='completed', name='web_search',
        result={'items': [{'title': '研究[甲]', 'url': url}, {'title': '重复', 'url': url},
                          {'title': '不可用', 'url': 'file:///example'}]})])
    assert len(web) == 1
    text = documents.document_references([attachment, *web, note, knowledge])
    assert '1. 附件读取' in text and '字符区间 [93, 98)' in text
    assert '3. 材料笔记引文' in text and '字符区间 [96, 98)' in text
    assert text.count(attachment['sha256']) == 2
    assert '4. 知识引文 [7] · 任务书 · v3 · 第 4 页' in text and knowledge['chunk_id'] in text
    assert r'第二节 \<例\>' in text
    assert r'2. [研究\[甲\]](https://example.org/a%28b%29?x=1&y=%20)' in text
    assert all(value not in text for value in ('未公开记录', '只供核对的摘录', '未核实解读', '\n## 插入标题'))
    assert documents.document_references(web).startswith('\n## 检索来源\n')
    assert not documents.document_references([])


def test_file_review_uses_coverage_only_for_scoped_tasks():
    assert documents.review_messages({})[0]['content'] == documents.REVIEW_INSTRUCTION
    messages = documents.review_messages({'research_coverage': {'total': 2, 'complete': 1}})
    assert '局部核对' in messages[0]['content'] and 'research_coverage' in messages[1]['content']


def test_assemble_two_sections_with_read_and_note_then_export_and_verify_version(
        environment, owner_engine, monkeypatch):
    from tests.test_autonomous_tasks import reply
    from tests.test_chat_runs import mocked
    from tests.test_planning_documents import perform
    from tests.test_planning_runtime import approved

    member, _, job = approved(environment, owner_engine, goal='根据任务书和材料笔记分两章组稿，导出 Word')
    raw = '按馆藏编号去重，至少 1,000 条有效记录。核算依据另附。'
    uploaded = member.post('/api/v1/files', files={'file': ('任务书.txt', raw.encode(), 'text/plain')}).json()
    job, read, data = perform(member, owner_engine, job, 'read_file', {'file_id': uploaded['id']})
    original = str(read['id'])
    job, note, result = perform(member, owner_engine, job, 'record_material_note', {
        'source_action_id': original, 'quote': '至少 1,000 条', 'finding': '尚待核实的假设'})
    citation = str(note['id'])
    sections = iter(['## 第二章\n\n按编号去重。', '## 第一章\n\n说明数量目标。'])
    mocked(monkeypatch, lambda request: reply(next(sections)))
    section_ids = []
    for title, sources in [('第二章', [original]), ('第一章', [citation])]:
        job, action, _ = perform(member, owner_engine, job, 'write_document_section', {
            'title': title, 'instructions': '仅说明本节依据，不据此推定验收结论', 'target_characters': 400,
            'source_action_ids': sources})
        section_ids.append(str(action['id']))
    args = {'title': '两章联调', 'section_action_ids': section_ids[::-1]}
    job, _, assembled = perform(member, owner_engine, job, 'assemble_document', args)
    assert assembled['source_action_ids'] == [citation, original]
    assert assembled['source_count'] == assembled['sections'] == 2
    file_id = assembled['file']['id']
    text = member.get(f'/api/v1/files/{file_id}/download').content.decode('utf-8')
    assert text.index('## 第一章') < text.index('## 第二章') < text.index('## 资料来源')
    assert text.index('1. 材料笔记引文') < text.index('2. 附件读取')
    frozen = result['material_note']
    assert f"[{frozen['offset']}, {frozen['end_offset']})" in text
    assert data['sha256'] in text and '尚待核实的假设' not in text and raw not in text
    job, _, exported = perform(member, owner_engine, job, 'export_document', {'file_id': file_id, 'format': 'docx'})
    assert exported['source_sha256'] == documents.digest(text)
    content = member.get(f'/api/v1/files/{exported["file"]["id"]}/download').content
    paragraphs = '\n'.join(p.text for p in Document(io.BytesIO(content)).paragraphs)
    assert paragraphs.index('第一章') < paragraphs.index('第二章') < paragraphs.index('材料笔记引文')
    assert data['sha256'] in paragraphs
    # 已经完成章节写作也不能复用失效的材料。更换标题避免触发重复动作校验。
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(uploaded['id'])).sha256 = '0' * 64
    with pytest.raises(ModelCallError) as error:
        perform(member, owner_engine, job, 'assemble_document', {**args, 'title': '复审稿'})
    assert error.value.code == 'TASK_ATTACHMENT_UNAVAILABLE'
