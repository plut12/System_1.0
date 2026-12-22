"""用可销毁组织和合成文档验证真实模型能将问答证据交给规划与学术报告流程。"""
import asyncio
import io
import os
import re
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from docx import Document
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.secrets import decrypt_api_key
from app.models.entities import ModelConfig
from app.workers import rag_worker, task_worker
from tests.test_autonomous_tasks import get, respond
from tests.test_chat_runs import ask, events
from tests.test_evidence_handoffs import scope_worker
from tests.test_rag_pipeline import setup_rag as setup_rag, submit


# 准备真实模型生成的回答与引用，供证据移交测试复用。
def live_model(admin, owner_engine, monkeypatch):
    with Session(owner_engine) as db:
        model = db.get(ModelConfig, UUID(os.environ['HANDOFF_TEST_MODEL_ID']))
        assert model.is_enabled and model.model_type == 'chat'
        args = {k: getattr(model, k) for k in ('provider', 'model_type', 'model_name', 'base_url', 'temperature', 'context_window_tokens')}
        if model.api_key_encrypted:
            args['api_key'] = decrypt_api_key(model.api_key_encrypted, model.org_id, model.id)
    config = admin.post('/api/v1/model-configs', json={**args, 'name': '引文交接验收', 'max_tokens': 2048})
    args.pop('api_key', None)
    assert config.status_code == 201
    monkeypatch.setattr(get_settings(), 'chat_request_timeout_seconds', 90)
    return config.json()


def real_answer(setup_rag, owner_engine, monkeypatch):
    env, admin, client, kb, _, engine = setup_rag
    scope_worker(monkeypatch, env.org_ids[0])
    config = live_model(admin, owner_engine, monkeypatch)
    for title, fact in [('甲组.txt', '甲组样件在常温下试验12小时。'), ('乙组.txt', '乙组样件在低温下试验36小时。')]:
        file = client.post('/api/v1/files', files={'file': (title, fact.encode(), 'text/plain')}).json()
        submit(client, kb, file)
        assert asyncio.run(rag_worker.process_one(engine, env.org_ids[0]))
    conv = client.post('/api/v1/conversations', json={'model_config_id': config['id'], 'knowledge_base_ids': [kb['id']]}).json()['id']
    end = events(ask(client, conv, '请比较甲乙两组试验温度条件和时长，并用编号分别引用两份记录。'))[-1]
    assert end['type'] == 'completed', (end['type'], end.get('code'))
    answer = end['message']
    sources = answer['run']['rag']['citations']
    assert len({s['document_id'] for s in sources}) == 2
    return client, config, conv, answer, sources


# 验证真实模型能据移交材料作比较，并指出证据缺失的条件。
@pytest.mark.skipif(not os.getenv('HANDOFF_TEST_MODEL_ID'), reason='requires an explicitly selected live model')
def test_real_model_comparison_and_missing_condition(setup_rag, owner_engine, monkeypatch, tmp_path):
    client, _, conv, answer, sources = real_answer(setup_rag, owner_engine, monkeypatch)
    receipt = client.post(f'/api/v1/conversations/{conv}/handoffs', json={'client_request_id': str(uuid4()), 'target': 'plan',
        'content': '用中文写一份简短的对比报告，分别标出甲乙的条件和时长，说明能否确定试验压力。不要推算。',
        'citations': [{'message_id': answer['id'], 'chunk_id': s['chunk_id']} for s in sources]}).json()
    assert asyncio.run(task_worker.process_one(owner_engine))
    respond(client, get(client, receipt['run_id']), 'approve')
    assert asyncio.run(task_worker.process_one(owner_engine))
    run = get(client, receipt['run_id'])
    assert run['status'] == 'completed', (run['last_error_code'], run['last_error_message'])
    file_id = next(a['id'] for a in run['state']['artifacts'] if a['name'].endswith('.md'))
    report = client.get(f'/api/v1/files/{file_id}/download').content.decode()
    word_id = next(a['id'] for a in run['state']['artifacts'] if a['name'].endswith('.docx'))
    exported = client.get(f'/api/v1/files/{word_id}/download')
    assert exported.status_code == 200
    word = Document(io.BytesIO(exported.content))
    paragraphs = [p.text for p in word.paragraphs]
    cells = [cell.text for table in word.tables for row in table.rows for cell in row.cells]
    visible = '\n'.join([*paragraphs, *cells])
    assert all(value in visible for value in ('常温', '低温', '12', '36', '压力', '甲组.txt', '乙组.txt'))
    output = Path(tmp_path) / '知识引文规划报告.md'
    output.write_text(report, encoding='utf-8')
    print(f'Live acceptance report: {output}')
    assert all(key in report for key in ('常温', '低温', '12', '36', '压力', '[1]', '[2]'))
    assert re.search('待核实|未提供|未记录|无法确定|未说明|未披露|未给出', report)


# 使用真实模型验证从学术证据移交到报告生成的流程。
@pytest.mark.skipif(not os.getenv('HANDOFF_TEST_MODEL_ID'), reason='requires an explicitly selected live model')
def test_real_academic_report(setup_rag, owner_engine, monkeypatch, tmp_path):
    from tests.test_academic_handoff import marine_template, complete_fields, deliver
    client, model, conv, answer, sources = real_answer(setup_rag, owner_engine, monkeypatch)
    template = marine_template(client, setup_rag[0].org_ids[0], owner_engine)
    receipt = client.post(f'/api/v1/conversations/{conv}/handoffs', json={'target': 'academic',
        'template_version_id': template['version_id'], 'client_request_id': str(uuid4()),
        'content': '比较两组的温度条件与试验时长，标明各自出处。试验压力资料缺失，请明确为待核实，勿推断。',
        'citations': [{'message_id': answer['id'], 'chunk_id': s['chunk_id']} for s in sources]})
    assert receipt.status_code == 201, receipt.text
    path = '/api/v1/academic/projects/' + receipt.json()['project_id']
    project = complete_fields(client, path, client.get(path).json())
    project, outputs = deliver(client, project, model, owner_engine, output_dir=tmp_path)
    evidence = {e['id']: e for e in client.get(path + '/evidence').json()['items']}
    cited = {e for section in project['document']['sections'] for e in section['evidence_ids']}
    assert {evidence[e]['chunk_id'] for e in cited} == {s['chunk_id'] for s in sources}
    output = tmp_path / '学术交接海工报告.txt'
    output.write_text(outputs['docx'], encoding='utf-8')
    print('Academic acceptance report:', output)
    verify_marine_exports(outputs)


# 按正文引用编号对照导出清单，核对文档与 PDF 中的来源。
def verify_marine_exports(outputs):
    # 对照原始记录，逐条检查两份交付文件中主张对应的可见引用编号。
    rows = {r['来源']: r for r in outputs['csv'] if r['正文引用编号']}
    for fmt in ('docx', 'pdf'):
        body, refs = ''.join(outputs[fmt].split()).rsplit('参考文献与证据范围', 1)
        for group, condition, hours in [('甲组', '常温', '12'), ('乙组', '低温', '36')]:
            row = rows[group + '.txt']
            number = re.escape('[' + row['正文引用编号'] + ']')
            assert row['原文'] == f'{group}样件在{condition}下试验{hours}小时。'
            assert re.search(group + r'[^；。甲乙]{0,45}' + condition + r'[^；。甲乙]{0,45}' + hours +
                             r'小时[^；。甲乙]{0,18}' + number, body), (group, fmt)
            entry = re.search(number + r'([^[]+)', refs).group(1)
            assert row['来源'] in entry and row['切片ID'] in entry
        assert re.search(r'压力[^。]{0,65}(待核实|缺失|未提供|未记录|无法确定|未说明|未披露|未给出)', body)

@pytest.mark.skipif(not os.getenv('HANDOFF_TEST_MODEL_ID'), reason='requires a configured live model')
def test_real_temporary_pdf_question(environment, owner_engine, monkeypatch, tmp_path):
    from tests.test_ask_files import files
    admin, member = environment.client('one_admin'), environment.client('one_member')
    model = live_model(admin, owner_engine, monkeypatch)
    attachments = files(member)
    conv = member.post('/api/v1/conversations', json={'model_config_id': model['id']}).json()
    assert not conv['knowledge_base_ids']
    q = '比较两份原件的温度条件与试验时长。分别用一行说明 A 组、B 组及各自出处，另用一行说明能否确定试验压力。'
    end = events(ask(member, conv['id'], q, attachment_ids=[a['id'] for a in attachments]))[-1]
    assert end['type'] == 'completed', (end['type'], end.get('code'))
    message = end['message']
    sources = message['run']['file_sources']['citations']
    output = tmp_path / '临时附件问答.md'
    output.write_text(message['content'] + '\n\n' + '\n'.join(
        f"[F{s['n']}] {s['name']} · {s['locator']} · {s['file_id']} · {s['text']}" for s in sources), encoding='utf-8')
    print('Ask acceptance:', output)
    for occurrence, condition, duration, file in [('A', '常温|室温|环境温度', '12', attachments[0]),
                                                  ('B', '低温', '36', attachments[1])]:
        ref = next(s for s in sources if s['file_id'] == file['id'] and s['page'] == 2)
        original = member.get(f"/api/v1/conversations/{conv['id']}/messages/{message['id']}/file-citations/{ref['n']}/download")
        assert original.status_code == 200
        folder = tmp_path / occurrence
        folder.mkdir(exist_ok=True)
        (folder / file['name']).write_bytes(original.content)
        assert any(occurrence in line and re.search(condition, line) and duration in line and
                   f"[F{ref['n']}]" in line for line in message['content'].splitlines()), message['content']
    assert any('压力' in line and re.search('未|不|缺|无法|待', line) for line in message['content'].splitlines())
