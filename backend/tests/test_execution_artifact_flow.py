"""验证默认权限下的分节写作、整稿组装和双格式导出，并检查动作检查点。

测试在默认权限下写入八个实际章节并导出两种格式，期间不逐工具提示确认。
"""
import asyncio

from app.modules.agents import loop_tools
from tests.test_autonomous_tasks import reply
from tests.test_chat_runs import mocked
from tests.test_planning_documents import perform
from tests.test_planning_runtime import approved


# 验证默认模式下八章节文稿能组装并导出文档和 PDF，无需逐项重复确认。
def test_default_eight_sections_assembly_docx_pdf_without_any_extra_confirmation(environment, owner_engine, monkeypatch):
    member, created, job = approved(environment, owner_engine, goal='写8节个人测试文稿并保存Markdown、DOCX和PDF')
    calls = []
    # 记录生成次数，为每个章节返回足量、可辨识的测试正文。
    def provider(request):
        calls.append(request)
        return reply(f'## 测试章节{len(calls)}\n\n' + '这是受控夹具生成的验收文稿，验证文件字节和权限流程。' * 24)
    # 一旦个人产物再次触发额外授权确认就使测试失败。
    def forbidden_confirmation(*args, **kwargs):
        raise AssertionError('Confirmed default run must not request a separate permission for personal artifacts')
    mocked(monkeypatch, provider)
    monkeypatch.setattr(member, 'post', forbidden_confirmation)
    section_ids = []
    for index in range(8):
        job, action, result = perform(member, owner_engine, job, 'write_document_section', {
            'title': f'章节{index + 1}', 'instructions': '生成当前测试章节，不检索网络', 'target_characters': 600})
        assert result['characters'] >= 300
        section_ids.append(str(action['id']))
    job, _, assembled = perform(member, owner_engine, job, 'assemble_document', {
        'title': '八节权限验收文稿', 'section_action_ids': section_ids})
    original = member.get(f'/api/v1/files/{assembled["file"]["id"]}/download').text
    assert all(f'测试章节{index + 1}' in original for index in range(8))
    for fmt, magic in [('docx', b'PK'), ('pdf', b'%PDF')]:
        job, _, result = perform(member, owner_engine, job, 'export_document', {'file_id': assembled['file']['id'], 'format': fmt})
        content = member.get(f'/api/v1/files/{result["file"]["id"]}/download')
        assert content.status_code == 200 and content.content.startswith(magic)
    assert len(calls) == 8


# 验证经工具分派执行时仍必须经过真实动作检查点。
def test_tool_dispatch_cannot_bypass_a_real_action_checkpoint():
    from app.integrations.models import ModelCallError
    import pytest
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(loop_tools.execute({}, {}, {'kind': 'tool', 'name': 'load_skill', 'arguments': {}}))
    assert caught.value.code == 'TASK_ACTION_CHANGED'
