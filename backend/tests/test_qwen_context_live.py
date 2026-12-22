"""按需用真实量化模型验证长文任务的上下文与工具路由，并检查已存大纲能重新发布。

设置 LIVE_QWEN_CONTEXT=1 后才向现有部署发起受限推理。仅重放公开来源元数据，原任务和服务器配置只读。
"""
import asyncio
import copy
import json
import os
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.entities import ModelConfig
from app.models.tasks import TaskAction, TaskRun
from app.modules.agents import loop_model, loop_tools
from app.modules.agents.loop_contracts import LoopAction
from app.services import task_runs as runs
from app.workers import task_worker
from tests.test_autonomous_tasks import create, get, respond, setup
from tests.test_planning_documents import stage
from tests.test_planning_runtime import approved

pytestmark = pytest.mark.skipif(os.getenv('LIVE_QWEN_CONTEXT') != '1', reason='explicit live inference opt-in required')
ORIGINAL = UUID('633420c9-d3ec-405c-9944-c7ffc6800305')
OUT = Path(os.environ['LIVE_QWEN_ARTIFACTS']).resolve() if os.getenv('LIVE_QWEN_ARTIFACTS') else Path(__file__).resolve().parents[2] / 'artifacts/qwen-context-implementation'


async def with_worker_heartbeat(job, awaitable):
    """使用生产环境的续租检查，不延长或绕过测试租约。"""
    from app.services import execution_access as access
    task = asyncio.create_task(awaitable)
    try:
        await access.bounded_renew(task_worker.renew, job)
        while not task.done():
            await asyncio.wait({task}, timeout=1)
            if not task.done():
                await access.bounded_renew(task_worker.renew, job)
        return await task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# 登记文稿动作后带工作进程心跳执行，并读取实际结果。
def perform(member, engine, job, name, arguments, *, kind='tool'):
    job, snapshot, action = stage(member, engine, job, name, arguments, kind=kind)
    result = asyncio.run(with_worker_heartbeat(job, loop_tools.execute(job, snapshot, action)))
    runs.finish_action(job, action['id'], result)
    return job, action, result


# 用只读事务取得已有运行和模型，供真实文稿恢复测试复用。
def source_fixture(engine):
    with Session(engine) as db, db.begin():
        db.execute(text('SET TRANSACTION READ ONLY'))
        run = db.get(TaskRun, ORIGINAL)
        model = db.get(ModelConfig, run.model_config_id)
        source = db.scalar(select(TaskAction).where(TaskAction.run_id == ORIGINAL,
            TaskAction.name == 'web_search', TaskAction.status == 'completed').order_by(TaskAction.position))
        checkpoint = db.scalar(select(TaskAction).where(TaskAction.run_id == ORIGINAL,
            TaskAction.name == 'write_document_section')).result['document_section']
        return ({'base_url': model.base_url, 'model_name': model.model_name, 'max_tokens': model.max_tokens,
                 'context_window_tokens': model.context_window_tokens, 'provider': model.provider},
                copy.deepcopy(source.result), copy.deepcopy(checkpoint),
                {'status': run.status, 'rounds': run.rounds, 'event_sequence': run.event_sequence})


# 验证已保存的大纲无需再调用模型就能重新发布。
def test_real_saved_outline_republishes_without_model_call(environment, owner_engine, monkeypatch):
    _, _, checkpoint, original = source_fixture(owner_engine)
    member, created, job = approved(environment, owner_engine)
    job, snapshot, action = stage(member, owner_engine, job, 'write_document_section', {
        'title': '隔离重放的已生成提纲', 'instructions': '仅恢复保存已有正文，不重新生成', 'target_characters': 1200})
    # 正文及哈希相同，夹具的授权范围内不含原始运行的引用。
    checkpoint['source_action_ids'] = []
    runs.child_checkpoint(job, action['id'], 'document_section', checkpoint)
    # 若恢复已有检查点触发模型调用，立即使测试失败。
    async def forbidden(*args, **kwargs):
        raise AssertionError('A saved checkpoint must not call the model again')
    monkeypatch.setattr(loop_model, 'text_call', forbidden)
    result = asyncio.run(loop_tools.execute(job, snapshot, action))
    runs.finish_action(job, action['id'], result)
    saved = member.get(f'/api/v1/files/{result["file"]["id"]}/download')
    assert saved.content.decode('utf-8') == checkpoint['content']
    assert result['sha256'] == checkpoint['sha256'] and result['characters'] == 2906
    assert source_fixture(owner_engine)[3] == original
    OUT.mkdir(exist_ok=True)
    (OUT / 'checkpoint-replay.json').write_text(json.dumps({'characters': result['characters'],
        'sha256': result['sha256'], 'model_calls': 0, 'original_run_unchanged': True}, indent=2), encoding='utf-8')


# 验证真实模型走原生路由后能生成长文并完成评审。
def test_live_q4_long_document_with_native_routing_and_complete_review(environment, owner_engine):
    model, sources, _, original = source_fixture(owner_engine)
    assert model['provider'] == 'ollama' and model['model_name'] == 'qwen3.8:27b'
    base = model['base_url'].rstrip('/')
    with httpx.Client(trust_env=False, timeout=20) as client:
        details = client.post(base + '/api/show', json={'model': model['model_name']}).raise_for_status().json()
    quant = details['details']['quantization_level']
    assert quant == 'Q4_K_M'
    admin, member, config, conv = setup(environment, 'ollama')
    response = admin.patch('/api/v1/model-configs/' + config['id'], json={
        **model, 'name': 'Qwen Q4隔离验证', 'model_type': 'chat', 'is_default': True,
        'temperature': 0.2, 'clear_api_key': True})
    assert response.status_code == 200
    plan = [{'id': key, 'title': title, 'acceptance': acceptance, 'status': 'pending'} for key, title, acceptance in [
        ('sources', '取得可追溯文献', '使用至少8条真实来源元数据，不声称阅读全文'),
        ('draft', '分节写作RAG综述正文', '分节完成6000至9000字符正文，基于摘要归纳，引用真实链接，不编造作者或实验结果'),
        ('assemble', '合并完整文稿', '各章节完整保留，形成可下载Markdown与来源清单'),
        ('export', '导出文稿', '保存DOCX和PDF文件'),
        ('review', '独立检查全文', '检查全部正文、来源和尾部，忠实反映原验收要求')]]
    goal = ('完成一份6000至9000字符的检索增强生成RAG文献综述。已有真实文献摘要和链接，'
            '按约1200字符分节撰写，说明摘要证据的局限，不编造作者、数据或阅读全文经历。'
            '交付Markdown、DOCX、PDF，并独立检查完整文稿。')
    created = create(member, conv, goal)
    job = task_worker.claim(owner_engine, org_id=environment.accounts['one_member'].org_id)
    runs.apply_action(job, LoopAction(action='plan', summary='隔离验证分节文稿与完整交付', tasks=plan))
    respond(member, get(member, created['id']), 'approve')
    job = task_worker.claim(owner_engine, org_id=job['org_id'])
    # 仅将公开来源的元数据重放到夹具自己的动作清单。
    saved_search = loop_tools.search
    # 重放已选来源，保持文稿生成使用的材料固定。
    async def replay(arguments):
        return sources
    loop_tools.search = replay
    try:
        job, source_action, _ = perform(member, owner_engine, job, 'web_search', {
            'query': 'retrieval augmented generation survey', 'source': sources['source'], 'limit': 8})
    finally:
        loop_tools.search = saved_search
    runs.apply_action(job, LoopAction(action='update_tasks', summary='已取得8条真实来源元数据',
        changes=[{'task_id': 'sources', 'status': 'completed', 'evidence_action_ids': [source_action['id']]}]))
    report = {'model': model['model_name'], 'quantization': quant, 'context': model['context_window_tokens'],
              'source_replay': True, 'sections': [], 'decisions': [], 'review': None}
    # 下载生成的章节并保存验收样本，供核对正文。
    def capture_section(result):
        OUT.mkdir(exist_ok=True)
        data = member.get(f'/api/v1/files/{result["file"]["id"]}/download').content
        (OUT / f'live-section-{len(report["sections"]):02d}.md').write_bytes(data)
    # 将本次真实模型验收结果以中文可读的 JSON 写入报告。
    def save_report():
        OUT.mkdir(exist_ok=True)
        (OUT / 'live-q4.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    sections = []
    try:
        # 原生输出约束决定下一步实际动作。动作只在当前夹具中调度，
        # 工具发现过程也设有明确上限。
        for _ in range(3):
            snapshot = runs.snapshot(job)
            decision = asyncio.run(with_worker_heartbeat(job, loop_model.decide(snapshot)))
            report['decisions'].append({'action': decision.action, 'name': decision.name,
                'metrics': snapshot['model_metrics'], 'estimate': snapshot['context_metrics']})
            save_report()
            if decision.action == 'focus_tools':
                runs.apply_action(job, decision)
                continue
            assert decision.action == 'tool' and decision.name == 'write_document_section'
            assert 300 <= decision.arguments.get('target_characters', 1200) <= 1800
            job, action, result = perform(member, owner_engine, job, decision.name, decision.arguments)
            sections.append(str(action['id']))
            report['sections'].append({'title': decision.arguments['title'], 'characters': result['characters'], 'metrics': result['model_metrics']})
            capture_section(result)
            break
        assert sections
        outlines = [('RAG基本流程与模块', '说明检索、索引、生成及证据组织的基本关系'),
                    ('检索与知识组织方法', '归纳文献摘要支持的检索方法与知识组织主题'),
                    ('生成与检索协同', '讨论检索和生成协同的研究问题与证据边界'),
                    ('评估与应用', '归纳评估维度与应用，未由摘要给出的数据不填写'),
                    ('挑战与研究展望', '归纳公开摘要支持的局限与研究方向，不声称验证未知事实')]
        for index, (title, instruction) in enumerate(outlines):
            # 分配剩余的目标篇幅，保留已经形成的完整草稿。
            used = sum(item['characters'] for item in report['sections'])
            target = max(400, min(1100, (8400 - used) // (len(outlines) - index)))
            job, action, result = perform(member, owner_engine, job, 'write_document_section', {
                'title': title, 'instructions': instruction + f'。写约{target}字符，篇幅控制在目标附近，使用所给真实链接引用，不生成编号参考文献表，不编造作者。',
                'target_characters': target, 'source_action_ids': [str(source_action['id'])]})
            sections.append(str(action['id']))
            report['sections'].append({'title': title, 'characters': result['characters'], 'metrics': result['model_metrics']})
            capture_section(result)
            save_report()
        if sum(item['characters'] for item in report['sections']) < 6000:
            job, action, result = perform(member, owner_engine, job, 'write_document_section', {
                'title': '证据覆盖与研究限制', 'instructions': '基于真实摘要补充各研究主题的证据覆盖限制，约1000字符，引用真实来源链接，不重复全文。',
                'target_characters': 1000, 'source_action_ids': [str(source_action['id'])]})
            sections.append(str(action['id']))
            report['sections'].append({'title': '证据覆盖与研究限制', 'characters': result['characters'], 'metrics': result['model_metrics']})
            capture_section(result)
        runs.apply_action(job, LoopAction(action='update_tasks', summary='各章节已保存', changes=[{'task_id': 'draft', 'status': 'completed', 'evidence_action_ids': sections}]))
        job, _, assembled = perform(member, owner_engine, job, 'assemble_document', {'title': 'RAG文献综述（Q4隔离验证）', 'section_action_ids': sections})
        whole = member.get(f'/api/v1/files/{assembled["file"]["id"]}/download').content
        (OUT / 'live-q4-document.md').write_bytes(whole)
        report.update(document_characters=assembled['characters'], source_count=assembled['source_count'], sha256=assembled['sha256'])
        assert sum(item['characters'] for item in report['sections']) >= 6000
        exports = []
        for fmt in ('docx', 'pdf'):
            job, _, exported = perform(member, owner_engine, job, 'export_document', {'file_id': assembled['file']['id'], 'format': fmt})
            data = member.get(f'/api/v1/files/{exported["file"]["id"]}/download').content
            assert data.startswith(b'PK' if fmt == 'docx' else b'%PDF-')
            (OUT / ('live-q4-document.' + fmt)).write_bytes(data)
            exports.append({'format': fmt, 'size_bytes': len(data)})
        report['exports'] = exports
        runs.apply_action(job, LoopAction(action='update_tasks', summary='合并与导出完成', changes=[{'task_id': key, 'status': 'completed'} for key in ('assemble', 'export')]))
        job, _, reviewed = perform(member, owner_engine, job, '', {'candidate_file_id': assembled['file']['id']}, kind='reflect')
        report['review'] = reviewed
        save_report()
        assert reviewed['passed'], reviewed['findings']
        runs.apply_action(job, LoopAction(action='update_tasks', summary='独立全文检查通过', changes=[{'task_id': 'review', 'status': 'completed'}]))
        final = get(member, created['id'])
        assert final['status'] == 'completed'
        report['status'] = final['status']
        report['model_metrics'] = final['state']['runtime'].get('model_metrics', {})
        assert source_fixture(owner_engine)[3] == original
        report['original_run_unchanged'] = True
        save_report()
    except Exception as error:
        report['status'] = 'failed'
        report['error_code'] = getattr(error, 'code', type(error).__name__)
        raise
    finally:
        save_report()
