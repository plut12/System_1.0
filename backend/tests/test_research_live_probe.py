"""按需用真实模型诊断检索收尾，验证已有证据能先写成文件再供后续决策读取。

设置 PLANNING_LIVE_RESEARCH=1 后执行两次真实协调决策，并生成所选 Markdown；只在测试夹具中授权并在结束后清理。
"""
import asyncio
import copy
import json
import os
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.secrets import decrypt_api_key, encrypt_api_key
from app.models.entities import ModelConfig
from app.models.tasks import TaskAction, TaskJob, TaskRun
from app.modules.agents import loop_model, loop_tools
from app.modules.agents.document_workspace import read_artifact
from app.services import task_runs as runs
from app.services.agent_runs import model_stamp
from app.workers import task_worker
from tests.test_autonomous_tasks import get, respond
from tests.test_planning_runtime import approved

ARTIFACTS = Path(__file__).resolve().parents[2] / 'artifacts/planning-search-loop'
SOURCE_RUN = UUID('84c9ec7a-4b71-4c08-a8cb-2896acd6ef4a')


# 在异步操作未结束期间定期维持续租，并传播操作结果。
async def with_lease(job, operation):
    pending = asyncio.create_task(operation)
    try:
        while not pending.done():
            await asyncio.wait({pending}, timeout=1)
            if not pending.done():
                await asyncio.to_thread(task_worker.renew, job)
        return await pending
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


# 验证真实模型先把现有证据写入文件，再根据已保存正文决策。
@pytest.mark.skipif(os.environ.get('PLANNING_LIVE_RESEARCH') != '1', reason='Explicit opt-in real selected-model diagnostic')
def test_real_model_materializes_existing_evidence_then_decides_from_saved_file(environment, owner_engine, monkeypatch):
    with Session(owner_engine) as db, db.begin():
        db.execute(text('SET TRANSACTION READ ONLY'))
        source = db.get(TaskRun, SOURCE_RUN)
        before = (source.status, source.rounds, source.event_sequence, source.last_error_code)
        original_state, request = copy.deepcopy(source.state), copy.deepcopy(source.request)
        model = db.get(ModelConfig, source.model_config_id)
        assert model.provider == 'ollama' and model_stamp(model) == source.model_snapshot
        config = {key: getattr(model, key) for key in ('provider', 'model_type', 'base_url', 'model_name',
            'temperature', 'max_tokens', 'context_window_tokens')}
        secret = decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else ''
        actions = [{'position': a.position, 'arguments': copy.deepcopy(a.arguments), 'result': copy.deepcopy(a.result)}
            for a in db.scalars(select(TaskAction).where(TaskAction.run_id == source.id,
                TaskAction.name == 'web_search', TaskAction.status == 'completed').order_by(TaskAction.position))]
    member, created, job = approved(environment, owner_engine, goal=request['content'], plan=original_state['tasks'])
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(created['id']))
        clone_model = db.get(ModelConfig, row.model_config_id)
        for key, value in config.items():
            setattr(clone_model, key, value)
        clone_model.api_key_encrypted = encrypt_api_key(secret, clone_model.org_id, clone_model.id) if secret else None
        db.flush()
        row.model_snapshot = model_stamp(clone_model)
        original_state.pop('_research', None)
        original_state.pop('research_retry_used', None)
        original_state['grants'] = []  # 由夹具所有者在下方授予自己的工具权限。
        row.state, row.request = original_state, request
        row.status, row.rounds, row.last_error_code = 'failed', 32, 'TASK_STEP_LIMIT'
        task = db.scalar(select(TaskJob).where(TaskJob.run_id == row.id))
        task.status, task.lease_token, task.lease_until = 'failed', None, None
        for action in actions:
            db.add(TaskAction(org_id=row.org_id, owner_id=row.owner_id, run_id=row.id,
                kind='tool', name='web_search', status='completed', **action))
    secret = None
    report = {'model': config['model_name'], 'source_run': str(SOURCE_RUN), 'original_unchanged': False,
        'public_evidence_actions_copied': len(actions), 'model_requests': 0, 'search_requests': 0,
        'decisions': [], 'scope': 'temporary isolated fixture organization'}
    original_stream = loop_model.stream_chat
    # 统计真实模型调用，并原样转发流式事件。
    async def trace(connection, messages, **kwargs):
        report['model_requests'] += 1
        async for item in original_stream(connection, messages, **kwargs):
            yield item
    # 一旦恢复后的综合写作重新发起搜索即记数并使测试失败。
    async def forbidden_search(arguments):
        report['search_requests'] += 1
        raise AssertionError('A recovered synthesis run must never contact a search endpoint')
    monkeypatch.setattr(loop_model, 'stream_chat', trace)
    monkeypatch.setattr(loop_tools, 'search', forbidden_search)
    try:
        resumed = member.post(f'/api/v1/task-runs/{created["id"]}/retry')
        if resumed.status_code != 200:
            report['retry_error'] = resumed.json().get('code')
        assert resumed.status_code == 200
        job = task_worker.claim(owner_engine, org_id=job['org_id'])
        snapshot = runs.snapshot(job)
        report['research'] = snapshot['state']['runtime']['research']
        assert report['research']['closed'] and snapshot['evidence_total'] > 0
        decision = asyncio.run(with_lease(job, loop_model.decide(snapshot)))
        report['decisions'].append({'action': decision.action, 'name': decision.name})
        assert decision.action == 'tool' and decision.name in {'write_document_section', 'save_markdown'}
        runs.apply_action(job, decision)
        current = get(member, created['id'])
        if current['status'] == 'waiting_tool':
            respond(member, current, 'allow_run')
            job = task_worker.claim(owner_engine, org_id=job['org_id'])
        snapshot = runs.snapshot(job)
        runs.start_action(job)
        action = snapshot['pending']
        found = asyncio.run(with_lease(job, loop_tools.execute(job, snapshot, action)))
        body, metadata = read_artifact(job, action['id'], found['file']['id'], allow_running=True)
        runs.finish_action(job, action['id'], found)
        report['saved_file'] = {'characters': len(body), 'sha256': metadata['sha256'], 'name': found['file']['name']}
        assert len(body) >= 300
        ARTIFACTS.joinpath('live-section.md').write_text(body, encoding='utf-8')
        snapshot = runs.snapshot(job)
        assert snapshot['state']['artifacts']
        following = asyncio.run(with_lease(job, loop_model.decide(snapshot)))
        report['decisions'].append({'action': following.action, 'name': following.name})
        assert following.action != 'plan'
        assert following.name != 'web_search'
        assert report['search_requests'] == 0
        report['status'] = 'passed'
    except Exception as error:
        report.update(status='failed', code=getattr(error, 'code', type(error).__name__))
        raise
    finally:
        with Session(owner_engine) as db, db.begin():
            db.execute(text('SET TRANSACTION READ ONLY'))
            source = db.get(TaskRun, SOURCE_RUN)
            report['original_unchanged'] = before == (source.status, source.rounds, source.event_sequence, source.last_error_code)
        ARTIFACTS.joinpath('live-probe.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
