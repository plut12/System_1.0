"""Opt-in acceptance capture. Supply MARINE_REVIEW_DIR containing sources/manifest.json."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from app.workers import agent_worker, rag_worker, task_worker
from tests.live_evidence_handoff import live_model
from tests.test_academic_handoff import marine_template
from tests.test_academic_writing import run
from tests.test_autonomous_tasks import get, respond
from tests.test_chat_runs import ask, events
from tests.test_rag_pipeline import setup_rag as setup_rag, submit

QUESTION = (
    '仅依据两份摘要比较两项海洋观测验证。分别说明 Dover Strait 的 Lagrangian drifter '
    '与 passive tracers、Iroise Sea 的 OSCAR 与 X-band radar：列出每项观测年月、海区、'
    '比较对象、定量结果及原文给出的空间分辨率（如适用）。两个指标能否直接比较？'
    '能否据此确定工程船的停工风速阈值？资料未给出的条件请标明待核实。每项事实紧跟对应原文引用。'
)


def write_json(folder, name, value):
    (folder / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


@pytest.mark.parametrize('target', ['ask', 'plan', 'academic'])
@pytest.mark.skipif(not (os.getenv('MARINE_REVIEW_DIR') and os.getenv('HANDOFF_TEST_MODEL_ID')),
                    reason='requires source packets and an explicit live model')
def test_marine_delivery(setup_rag, owner_engine, monkeypatch, target):
    root = Path(os.environ['MARINE_REVIEW_DIR'])
    quote_guidance = target == 'academic' and os.getenv('MARINE_SHORT_QUOTES') == '1'
    folder = root / ('academic-assisted' if quote_guidance else target)
    folder.mkdir()  # Archive the previous run before repeating a generation.
    env, admin, client, kb, _, engine = setup_rag
    model = live_model(admin, owner_engine, monkeypatch)
    files = []
    manifest = json.loads((root / 'sources/manifest.json').read_text(encoding='utf-8'))
    if target != 'ask':
        fields = {k: kb[k] for k in ('name', 'description', 'visibility', 'embedding_model_id', 'rerank_model_id')}
        changed = client.patch('/api/v1/rag/knowledge-bases/' + kb['id'], json={
            **fields, 'chunk_size': 2850, 'chunk_overlap': 450, 'expected_revision': kb['revision']})
        assert changed.status_code == 200
    for source in manifest:
        path = root / 'sources' / source['packet']
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == source['packet_sha256']
        upload = client.post('/api/v1/files', files={'file': (path.name, data, 'application/pdf')})
        assert upload.status_code == 201
        files.append(upload.json()['id'])
        if target != 'ask':
            job = submit(client, kb, upload.json())
            assert asyncio.run(rag_worker.process_one(engine, env.org_ids[0]))
            assert client.get('/api/v1/rag/index-jobs/' + job['job_id']).json()['status'] == 'succeeded'
    conversation = client.post('/api/v1/conversations', json={
        'model_config_id': model['id'], 'knowledge_base_ids': [] if target == 'ask' else [kb['id']]}).json()
    write_json(folder, 'request.json', dict(question=QUESTION, model=model['model_name'], files=files,
                                            conversation=conversation['id'], knowledge_bases=conversation['knowledge_base_ids']))
    extra = {'attachment_ids': files} if target == 'ask' else {}
    end = events(ask(client, conversation['id'], QUESTION, **extra))[-1]
    assert end['type'] == 'completed', (end['type'], end.get('code'), end.get('message', '') if end['type']=='error' else '')
    message = end['message']
    (folder / 'answer.md').write_text(message['content'], encoding='utf-8')
    if target == 'ask':
        report = message['run']['file_sources']
        write_json(folder, 'file-citations.json', report)
        for ref in report['citations']:
            response = client.get(f"/api/v1/conversations/{conversation['id']}/messages/{message['id']}/file-citations/{ref['n']}/download")
            assert response.status_code == 200
            source = next(s for s in manifest if s['packet'] == ref['name'])
            assert source['packet_sha256'] == ref['sha256'] == hashlib.sha256(response.content).hexdigest()
        return
    citations = message['run']['rag']['citations']
    write_json(folder, 'kb-citations.json', citations)
    selected = []
    for source, keyword in zip(manifest, ('~50%', '0.2 m'), strict=True):
        matches = [c for c in citations if c['filename'] == source['packet'] and keyword in c['text']]
        assert matches, (source['packet'], [(c['filename'], c['page']) for c in citations])
        selected.append(max(matches, key=lambda c: len(c['text'])))
    body = dict(client_request_id=str(uuid4()), target=target, content=QUESTION,
                citations=[{'message_id': message['id'], 'chunk_id': c['chunk_id']} for c in selected])
    if target == 'academic':
        body['template_version_id'] = marine_template(client, env.org_ids[0], owner_engine)['version_id']
    write_json(folder, 'handoff.json', body)
    response = client.post(f"/api/v1/conversations/{conversation['id']}/handoffs", json=body)
    assert response.status_code == 201, response.text
    receipt = response.json()
    write_json(folder, 'receipt.json', receipt)
    if target == 'plan':
        assert asyncio.run(task_worker.process_one(owner_engine))
        respond(client, get(client, receipt['run_id']), 'approve')
        assert asyncio.run(task_worker.process_one(owner_engine))
        result = get(client, receipt['run_id'])
        write_json(folder, 'actions.json', dict(status=result['status'], progress=result['evidence_progress'],
                   actions=[{'name': a['name'], 'status': a['status']} for a in result['actions']]))
        assert result['status'] == 'completed', (result['last_error_code'], result['last_error_message'])
        write_json(folder, 'evidence.json', client.get('/api/v1/task-runs/' + receipt['run_id'] + '/evidence').json())
        for artifact in result['state']['artifacts']:
            response = client.get('/api/v1/files/' + artifact['id'] + '/download')
            assert response.status_code == 200
            (folder / ('report' + Path(artifact['name']).suffix)).write_bytes(response.content)
    else:
        path = '/api/v1/academic/projects/' + receipt['project_id']
        if os.getenv('MARINE_CAPTURE_VALIDATION') == '1':
            from app.modules.academic import workflow
            validate = workflow.valid_evidence
            snapshots = []
            def observe(value, passages, source):
                snapshots.append(dict(source=source['title'], model_items=value['items'],
                                      passages=[{'id': p['id'], 'text': p['text']} for p in passages]))
                write_json(folder, 'quote-validation.json', snapshots)
                return validate(value, passages, source)
            monkeypatch.setattr(workflow, 'valid_evidence', observe)
        project = client.get(path).json()
        conditions = QUESTION
        if quote_guidance:
            conditions += (' 抽取英文证据时，每次引用同一行内连续的几个英文词，可拆成多条短引。'
                           '照录大小写、原有单位、空格和标点，避免跨越边栏行号。解释另写。')
        write_json(folder, 'writing-input.json', {'conditions': conditions})
        changed = client.patch(path, json={'expected_revision': project['revision'], 'target_length': 1000,
                               'fields': {**project['fields'], 'conditions': conditions}})
        assert changed.status_code == 200
        project = changed.json()
        history = []
        for command, expected in [('prepare', 'awaiting_outline'), ('compose', 'review_required'), ('export', 'ready')]:
            job, _ = run(client, project, model, command)
            for attempt in range(2):
                assert asyncio.run(agent_worker.process_one(owner_engine))
                project = client.get(path).json()
                history.append(dict(command=command, attempt=attempt+1, state=project['state'],
                                    code=project['run'].get('error_code'), run=job['run_id']))
                write_json(folder, 'stages.json', history)
                if project['state'] == expected:
                    break
                if attempt == 0 and project['state'] == 'failed':
                    retry = client.post('/api/v1/agents/runs/' + job['run_id'] + '/retry')
                    assert retry.status_code == 200, retry.text
            assert project['state'] == expected, history[-1]
            if command == 'prepare':
                updated = client.patch(path + '/outline', json={'expected_revision': project['revision'],
                                       'outline': project['outline'], 'confirmed': True})
            elif command == 'compose':
                updated = client.post(path + '/acceptance', json={'expected_revision': project['revision'],
                                      'document_revision': project['document_revision']})
            else:
                break
            assert updated.status_code == 200, updated.text
            project = updated.json()
        for item in project['exports']:
            if item['format'] in ('docx', 'pdf', 'csv'):
                response = client.get('/api/v1/files/' + item['file_id'] + '/download')
                assert response.status_code == 200
                (folder / ('report.' + item['format'])).write_bytes(response.content)
        write_json(folder, 'sections.json', project['document']['sections'])
        write_json(folder, 'evidence.json', client.get(path + '/evidence').json())
