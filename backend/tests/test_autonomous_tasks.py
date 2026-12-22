"""真实任务 API、数据库、Worker、模型协议和授权边界；仅隔离组织。"""
import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, update, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.integrations import chat_stream
from app.integrations.models import ModelCallError
from app.models.entities import Message, FileAsset
from app.models.tasks import TaskRun, TaskJob, TaskAction, TaskEvent
from app.modules.agents import loop_model, loop_tools
from app.modules.agents.loop_contracts import LoopAction
from app.services import task_runs as runs
from app.workers import task_worker
from tests.test_chat_runs import configured, mocked
from tests.test_model_stream import ByteStream

PLAN = [{'id': 'research', 'title': '读取证据并分析', 'acceptance': '引用原始材料，给出可信结论', 'status': 'pending'}]
FINAL = '已读取项目资料：已完成需求分析。建议先核对验收清单，再安排阶段评审。'


# 只为当前隔离组织创建规划会话，避免占用真实组织的任务。
def setup(environment, provider='api'):
    admin, member, model, conv = configured(environment, provider)
    assert member.patch(f'/api/v1/conversations/{conv}/mode', json={'chat_mode': 'plan'}).status_code == 200
    return admin, member, model, conv


# 创建幂等任务并返回实际公开快照。
def create(member, conv, content='请分析项目资料并提出下一步建议', request_id=None):
    response = member.post(f'/api/v1/conversations/{conv}/task-runs', json={
        'content': content, 'client_request_id': str(request_id or uuid4())})
    assert response.status_code == 201, response.text
    return response.json()


# 通过真实 HTTP 端点读取状态，保留失败响应作为证据。
def get(member, ident):
    response = member.get('/api/v1/task-runs/' + str(ident))
    assert response.status_code == 200, response.text
    return response.json()


# 提交人工决定时使用当前检查点版本，测试不直接修改业务状态。
def respond(member, run, decision, **extra):
    response = member.post(f'/api/v1/task-runs/{run["id"]}/respond', json={'revision': run['revision'], 'decision': decision, **extra})
    assert response.status_code == 200, response.text
    return response.json()


# 受控服务返回真实 API 或 Ollama 流，保留应用解析、校验和清理实现。
def reply(value, provider='api'):
    content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if provider == 'api':
        data = ('data: ' + json.dumps({'choices': [{'delta': {'content': content}, 'finish_reason': 'stop'}]}) + '\n\ndata: [DONE]\n\n').encode()
    else:
        data = (json.dumps({'message': {'content': content}, 'done': True, 'done_reason': 'stop'}) + '\n').encode()
    return httpx.Response(200, stream=ByteStream([data[i:i + 17] for i in range(0, len(data), 17)]))


# 让 Worker 仅领取本夹具组织的任务，不接触现有工作台排队记录。
def isolated_worker(monkeypatch, environment):
    original = task_worker.claim
    org = environment.accounts['one_member'].org_id
    monkeypatch.setattr(task_worker, 'claim', lambda engine: original(engine, org_id=org))


# 驱动真实 Worker 直到持久人工等待或终态，接口和事务不会被替换。
def work(engine):
    assert asyncio.run(task_worker.process_one(engine)) is True


# 覆盖提问→批准→真实文件/子代理→反思失败重做→交付，并验证 API/Ollama 两协议。
@pytest.mark.parametrize('provider', ['api', 'ollama'])
def test_full_loop_real_tools_subagent_reflection_and_delivery(environment, owner_engine, monkeypatch, provider):
    admin, member, model, conv = setup(environment, provider)
    monkeypatch.setattr(get_settings(), 'ollama_num_ctx', 16384)
    saved = admin.patch('/api/v1/model-configs/' + model['id'], json={**model, 'context_window_tokens': 65536})
    assert saved.status_code == 200, saved.text
    isolated_worker(monkeypatch, environment)
    file = member.post('/api/v1/files', files={'file': ('证据.txt', '已完成需求分析。'.encode(), 'text/plain')}).json()
    parent, reviews, child, captured = [], [], [], []
    # 只控制模型协议边界，下一动作来自实际结构化模型响应。
    def handler(request):
        body = json.loads(request.content); captured.append(body)
        if provider == 'ollama':
            assert body['options']['num_ctx'] == 65536
        assert request.headers['Authorization'] == 'Bearer test-secret-key'
        instruction = body['messages'][0]['content']
        context = json.loads(body['messages'][1]['content'])
        if loop_model.POLICY in instruction or loop_model.LEAN_COORDINATOR_POLICY in instruction:
            parent.append(context); step = len(parent)
            choices = {
                1: {'action': 'ask', 'summary': '需要确认报告用途', 'questions': [{'id': 'scope', 'text': '报告面向谁？', 'options': ['项目负责人', '开发团队'], 'multiple': False}]},
                2: {'action': 'plan', 'summary': '先读取原始证据，再分析和检查', 'tasks': PLAN},
                3: {'action': 'tool', 'summary': '读取本人原始证据', 'name': 'read_file', 'task_id': 'research', 'arguments': {'file_id': file['id']}},
                4: {'action': 'delegate', 'summary': '委派资料分析子代理', 'name': 'research', 'task_id': 'research', 'arguments': {'task': '分析项目下一步', 'context': '已完成需求分析。'}},
                5: {'action': 'update_tasks', 'summary': '资料分析已完成', 'tasks': [{**PLAN[0], 'status': 'completed'}]},
                6: {'action': 'reflect', 'summary': '独立检查候选交付', 'arguments': {'candidate': FINAL}},
                7: {'action': 'delegate', 'summary': '根据检查缺口再次审阅', 'name': 'reviewer', 'arguments': {'task': '核对建议的依据', 'context': FINAL}},
                8: {'action': 'reflect', 'summary': '对修订结果再次检查', 'arguments': {'candidate': FINAL}},
                9: {'action': 'final', 'summary': '交付最终结论', 'content': FINAL},
            }
            if step == 4:
                assert any('已完成需求分析' in item.get('result', '') for item in context['observations'])
            return reply(choices[step], provider)
        if '独立交付检查员' in instruction:
            reviews.append(context)
            return reply({'passed': len(reviews) > 1, 'findings': ['核对建议依据'] if len(reviews) == 1 else [], 'next_action': '再次审阅' if len(reviews) == 1 else '可以交付'}, provider)
        child.append(context)
        assert '已完成需求分析' in context['context']
        return reply('已核对提供资料，建议具有原始事实依据。', provider)
    mocked(monkeypatch, handler)
    initial = create(member, conv)
    work(owner_engine); run = get(member, initial['id'])
    assert run['status'] == 'waiting_input' and len(parent) == 1
    account = environment.accounts['one_member']
    with Session(owner_engine) as db:
        assert db.scalar(select(TaskJob.status).where(TaskJob.run_id == UUID(run['id']))) == 'waiting'
    respond(member, run, 'answer', answers={'scope': '项目负责人'})
    work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'waiting_plan' and run['state']['approved_version'] is None
    assert not run['actions'] and len(parent) == 2
    stale = run['revision']; respond(member, run, 'approve')
    assert member.post(f'/api/v1/task-runs/{run["id"]}/respond', json={'revision': stale, 'decision': 'approve'}).status_code == 409
    work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'completed', run
    assert len(parent) == 8 and len(child) == 2 and len(reviews) == 2
    assert [item['name'] for item in run['actions']] == ['read_file', 'research', 'reflect', 'reviewer', 'reflect']
    assert all(item['status'] == 'completed' for item in run['actions'])
    assert run['state']['reviewed'] and run['state']['tasks'][0]['status'] == 'completed'
    messages = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert len(messages) == 2 and messages[-1]['content'] == FINAL and messages[-1]['status'] == 'complete'
    assert 'test-secret-key' not in json.dumps(run) and 'observations' not in run['state']
    with Session(owner_engine) as db:
        assert db.scalar(select(TaskJob.status).where(TaskJob.run_id == UUID(run['id']))) == 'succeeded'
        sequences = db.scalars(select(TaskEvent.sequence).where(TaskEvent.run_id == UUID(run['id'])).order_by(TaskEvent.sequence)).all()
        assert sequences == list(range(1, len(sequences) + 1))


# 网络与产物必须先停在许可点，拒绝、仅一次与任务级许可具有不同后续结果。
def test_tool_approval_deny_and_idempotent_artifact(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    decisions = iter([
        {'action': 'plan', 'summary': '创建交付文件', 'tasks': PLAN},
        {'action': 'tool', 'summary': '搜索公开证据', 'name': 'web_search', 'arguments': {'query': 'RAG', 'source': 'arxiv'}},
        {'action': 'tool', 'summary': '根据拒绝决定仅保存已有材料', 'name': 'save_markdown', 'arguments': {'name': '交付.md', 'content': '# 交付\n已有材料结论'}},
        {'action': 'update_tasks', 'summary': '文件已保存', 'tasks': [{**PLAN[0], 'status': 'completed'}]},
        {'action': 'reflect', 'summary': '核对交付', 'arguments': {'candidate': FINAL}},
        {'action': 'final', 'summary': '完成', 'content': FINAL}])
    # 模型提出的联网请求会由应用暂停，不把模型文字当作授权。
    def handler(request):
        body = json.loads(request.content)
        return reply(next(decisions) if any(policy in body['messages'][0]['content'] for policy in
            (loop_model.POLICY, loop_model.LEAN_COORDINATOR_POLICY)) else {'passed': True, 'findings': [], 'next_action': '交付'})
    mocked(monkeypatch, handler)
    called = []
    # 被拒绝的公开检索绝不能发生网络副作用。
    async def forbidden(values):
        called.append(values); raise AssertionError('未经许可发生联网')
    monkeypatch.setattr(loop_tools, 'search', forbidden)
    run = create(member, conv)
    # 显式迁移的旧检查点仍要求原有写入确认。
    with Session(owner_engine) as db, db.begin():
        db.get(TaskRun, UUID(run['id'])).permission_snapshot = {}
    work(owner_engine); run = get(member, run['id'])
    respond(member, run, 'approve'); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'waiting_tool' and not called
    respond(member, run, 'deny'); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'waiting_tool' and run['state']['pending']['name'] == 'save_markdown'
    assert member.get('/api/v1/files').json()['total'] == 0
    respond(member, run, 'allow_run'); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'completed' and run['state']['grants'] == ['save_markdown']
    assert not called and run['actions'][0]['status'] == 'denied'
    file = run['state']['artifacts'][0]
    downloaded = member.get('/api/v1/files/' + file['id'] + '/download')
    assert downloaded.status_code == 200 and '已有材料结论' in downloaded.text
    assert member.get('/api/v1/files').json()['total'] == 1


# 跨成员、跨组织、审计角色均不能读取或恢复其他人的检查点。
def test_ownership_idempotency_and_mode_validation(environment, owner_engine):
    _, member, _, conv = setup(environment)
    ident = uuid4(); run = create(member, conv, request_id=ident)
    again = create(member, conv, request_id=ident)
    assert again['id'] == run['id']
    assert member.post(f'/api/v1/conversations/{conv}/task-runs', json={'content': '不同任务', 'client_request_id': str(ident)}).status_code == 409
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == 2
    for user in ['one_admin', 'two_member']:
        client = environment.client(user)
        assert client.get('/api/v1/task-runs/' + run['id']).status_code == 404
        assert client.post('/api/v1/task-runs/' + run['id'] + '/cancel').status_code == 404
    assert environment.client('one_auditor').get('/api/v1/task-runs/' + run['id']).status_code == 403
    member.post('/api/v1/task-runs/' + run['id'] + '/cancel')
    assert member.patch(f'/api/v1/conversations/{conv}/mode', json={'chat_mode': 'ask'}).status_code == 200
    response = member.post(f'/api/v1/conversations/{conv}/task-runs', json={'content': '任务', 'client_request_id': str(uuid4())})
    assert response.status_code == 409
    account = environment.accounts['one_member']
    with SessionFactory.begin() as db:
        other = environment.accounts['two_member']
        set_memory_scope(db, other.org_id, other.member_id)
        assert not list(db.scalars(select(TaskRun))) and not list(db.scalars(select(TaskEvent)))


# 模型不能越过计划确认或将未复核正文作为最终结果，错误动作只能被有界纠正。
def test_invalid_actions_cannot_bypass_plan_or_final_review(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    # 故意让模型在计划确认前要求执行文件工具。
    mocked(monkeypatch, lambda request: reply({'action': 'tool', 'summary': '直接执行', 'name': 'save_markdown', 'arguments': {'name': '绕过.md', 'content': '不能保存'}}))
    run = create(member, conv); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'failed' and run['last_error_code'] == 'TASK_PLAN_REQUIRED'
    assert not run['actions'] and member.get('/api/v1/files').json()['total'] == 0


# 停止等待中的任务使旧确认立即失效，不会因重载或迟到响应继续执行。
def test_cancel_waiting_invalidates_response(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, lambda request: reply({'action': 'plan', 'summary': '等待批准', 'tasks': PLAN}))
    run = create(member, conv); work(owner_engine); run = get(member, run['id']); revision = run['revision']
    assert member.post('/api/v1/task-runs/' + run['id'] + '/cancel').status_code == 200
    assert member.post('/api/v1/task-runs/' + run['id'] + '/respond', json={'revision': revision, 'decision': 'approve'}).status_code == 409
    assert get(member, run['id'])['status'] == 'cancelled'
    assert asyncio.run(task_worker.process_one(owner_engine)) is False


# 文稿子 Agent 必须执行真实三阶段，并用其结构化终稿导出可下载 DOCX/PDF。
def test_manuscript_workflow_and_real_docx_pdf_exports(environment, owner_engine, monkeypatch):
    from tests.test_manuscript_agent import SAMPLE
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    parents, stages = [], []
    # 协调和文稿阶段分别检查真实请求，导出不使用伪造文件字节。
    def handler(request):
        body = json.loads(request.content); prompt = body['messages'][0]['content']
        context = json.loads(body['messages'][1]['content'])
        if loop_model.POLICY in prompt or loop_model.LEAN_COORDINATOR_POLICY in prompt:
            parents.append(context); step = len(parents)
            previous = next((item['id'] for item in context['observations'] if item.get('kind') == 'delegate'), None)
            choices = {
                1: {'action': 'plan', 'summary': '生成并导出文稿', 'tasks': PLAN},
                2: {'action': 'delegate', 'summary': '调用文稿生成工作流', 'name': 'manuscript', 'arguments': {'title': SAMPLE['title'], 'task': '根据已知材料写阶段汇报', 'context': '已完成需求分析。', 'target_length': 600}},
                3: {'action': 'tool', 'summary': '导出 Word', 'name': 'export_document', 'arguments': {'action_id': previous, 'format': 'docx'}},
                4: {'action': 'tool', 'summary': '导出 PDF', 'name': 'export_document', 'arguments': {'action_id': previous, 'format': 'pdf'}},
                5: {'action': 'update_tasks', 'summary': '两个格式均已保存', 'tasks': [{**PLAN[0], 'status': 'completed'}]},
                6: {'action': 'reflect', 'summary': '检查交付', 'arguments': {'candidate': FINAL}},
                7: {'action': 'final', 'summary': '交付', 'content': FINAL},
            }
            return reply(choices[step])
        if '独立交付检查员' in prompt:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        if '请规划完整' in prompt:
            stages.append('planning'); return reply({'sections': ['当前进展', '后续计划']})
        if '按提纲起草完整文稿' in prompt:
            stages.append('drafting'); return reply(SAMPLE)
        stages.append('reviewing'); return reply({'notes': ['已检查材料'], 'document': SAMPLE})
    mocked(monkeypatch, handler)
    run = create(member, conv); work(owner_engine); run = get(member, run['id'])
    respond(member, run, 'approve'); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'completed' and stages == ['planning', 'drafting', 'reviewing']
    assert run['status'] == 'completed', run
    assert len(run['state']['artifacts']) == 2 and len(stages) == 3
    for file in run['state']['artifacts']:
        response = member.get('/api/v1/files/' + file['id'] + '/download')
        assert response.status_code == 200
        assert response.content.startswith(b'PK' if file['name'].endswith('.docx') else b'%PDF')


# 计划调整递增批准版本，旧许可不成立；仅一次许可不能放行下一次同名工具。
def test_replan_and_one_time_permission(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    calls, searches = [], []
    decisions = iter([
        {'action': 'plan', 'summary': '初步计划', 'tasks': PLAN},
        {'action': 'plan', 'summary': '已按调整意见重新规划', 'tasks': [{**PLAN[0], 'acceptance': '补充最新公开证据'}]},
        {'action': 'tool', 'summary': '第一次检索', 'name': 'web_search', 'arguments': {'query': 'RAG methods'}},
        {'action': 'tool', 'summary': '第二次检索', 'name': 'web_search', 'arguments': {'query': 'RAG evaluation'}},
        {'action': 'ask', 'summary': '请确认后续方向', 'questions': [{'id': 'next', 'text': '后续需要什么？'}]},
    ])
    # 捕获实际协调请求，确认调整意见进入下一轮模型上下文。
    def handler(request):
        body = json.loads(request.content); calls.append(body)
        return reply(next(decisions))
    # 模拟公开检索传输结果，用调用次数验证授权时机。
    async def search(values):
        searches.append(values); return {'items': [{'title': '公开论文', 'url': 'https://arxiv.org/abs/1234.56789'}]}
    mocked(monkeypatch, handler); monkeypatch.setattr(loop_tools, 'search', search)
    run = create(member, conv); work(owner_engine); run = get(member, run['id']); first = run['revision']
    respond(member, run, 'revise', text='需要最新公开证据'); work(owner_engine); run = get(member, run['id'])
    assert run['state']['plan_version'] == 2 and run['state']['approved_version'] is None
    assert '需要最新公开证据' in json.dumps(calls[-1], ensure_ascii=False)
    assert member.post('/api/v1/task-runs/' + run['id'] + '/respond', json={'revision': first, 'decision': 'approve'}).status_code == 409
    respond(member, run, 'approve'); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'waiting_tool' and searches == []
    respond(member, run, 'allow_once'); work(owner_engine); run = get(member, run['id'])
    assert len(searches) == 1 and run['status'] == 'waiting_tool' and run['state']['grants'] == []
    respond(member, run, 'allow_run'); work(owner_engine); run = get(member, run['id'])
    assert len(searches) == 2 and run['status'] == 'waiting_input' and run['state']['grants'] == []
    assert [action['authorization']['source'] for action in run['actions']] == ['user_once', 'user_run']


# 过期租约不能保存结果；新领取保留同一个动作和文稿检查点。
def test_expired_lease_fences_old_worker_and_preserves_checkpoint(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, lambda request: reply({'action': 'plan', 'summary': '先批准计划', 'tasks': PLAN}))
    run = create(member, conv); work(owner_engine); run = get(member, run['id']); respond(member, run, 'approve')
    job = task_worker.claim(owner_engine); runs.snapshot(job)
    runs.apply_action(job, LoopAction(action='delegate', summary='恢复文稿子任务', name='manuscript', arguments={'task': '写报告'}))
    snapshot = runs.snapshot(job); action_id = snapshot['pending']['id']; runs.start_action(job)
    outline = {'sections': ['现状与建议']}
    runs.child_checkpoint(job, action_id, 'outline', outline)
    with Session(owner_engine) as db, db.begin():
        db.execute(update(TaskJob).where(TaskJob.id == job['id']).values(lease_until=datetime.now(UTC) - timedelta(seconds=1)))
    with pytest.raises(ModelCallError, match='租约已经过期'):
        runs.finish_action(job, action_id, {'content': '旧结果'})
    replacement = task_worker.claim(owner_engine)
    assert replacement['lease_token'] != job['lease_token'] and replacement['attempts'] == 2
    resumed = runs.snapshot(replacement)
    assert resumed['pending']['id'] == action_id and resumed['pending']['result']['outline'] == outline
    with pytest.raises(ModelCallError):
        runs.progress(job, '旧 Worker 不得覆盖')


# 停用模型会在推理前失败，权限撤销会在人工恢复时重新检查。
def test_model_change_and_permission_revocation(environment, owner_engine, monkeypatch):
    from app.models.entities import RolePermission
    admin, member, model, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, lambda request: reply({'action': 'plan', 'summary': '计划', 'tasks': PLAN}))
    run = create(member, conv); work(owner_engine); run = get(member, run['id'])
    assert member.patch(f'/api/v1/conversations/{conv}/model', json={'model_config_id': None}).status_code == 409
    assert member.patch(f'/api/v1/conversations/{conv}/mode', json={'chat_mode': 'ask'}).status_code == 409
    account = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        db.execute(RolePermission.__table__.delete().where(RolePermission.org_id == account.org_id,
            RolePermission.role_id == account.role_id, RolePermission.permission_code == 'agents:use'))
    assert member.post('/api/v1/task-runs/' + run['id'] + '/respond', json={'revision': run['revision'], 'decision': 'approve'}).status_code == 403
    member.post('/api/v1/task-runs/' + run['id'] + '/cancel')


# 取消在途规划会关闭实际模型响应流，而不占用等待用户的 Worker 槽。
def test_inflight_cancel_closes_model_stream(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    upstream = ByteStream([b'\n'] * 100, delay=.1)
    connected = asyncio.Event()
    # 先确认模型传输已建立，再验证在途取消的关闭行为。
    def connected_response(request):
        connected.set()
        return httpx.Response(200, stream=upstream)
    mocked(monkeypatch, connected_response)
    run = create(member, conv)
    # 将真实取消端点与后台执行并发，按持久状态验证实际中断。
    async def scenario():
        task = asyncio.create_task(task_worker.process_one(owner_engine))
        await asyncio.wait_for(connected.wait(), timeout=10)
        response = await asyncio.to_thread(member.post, '/api/v1/task-runs/' + run['id'] + '/cancel')
        assert response.status_code == 200
        await asyncio.wait_for(task, timeout=5)
    asyncio.run(scenario())
    assert upstream.closed and get(member, run['id'])['status'] == 'cancelled'


# 固定 HTTPS 服务端点解析真实协议，查询文本不能改写主机或变成内网抓取。
@pytest.mark.parametrize('source', ['arxiv', 'crossref', 'wikipedia', 'github'])
def test_public_search_protocol_and_endpoint_allowlist(monkeypatch, source):
    requests = []
    # 受控公开服务响应覆盖 XML 与三种 JSON 格式。
    def handler(request):
        requests.append(request)
        if source == 'arxiv':
            return httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>RAG paper</title><id>https://arxiv.org/abs/1234.56789</id><summary>Evidence</summary></entry></feed>')
        bodies = {'crossref': {'message': {'items': [{'title': ['RAG paper'], 'URL': 'https://doi.org/10.1/example'}]}},
                  'wikipedia': {'query': {'search': [{'title': 'RAG', 'pageid': 42, 'snippet': '<b>Evidence</b>'}]}},
                  'github': {'items': [{'full_name': 'org/repo', 'html_url': 'https://github.com/org/repo', 'description': 'Evidence', 'stargazers_count': 1, 'updated_at': '2026-10-20'}]}}
        return httpx.Response(200, json=bodies[source])
    original = httpx.AsyncClient
    # 只替换 HTTP 传输边界，不替换工具 URL 构造、大小限制和解析逻辑。
    monkeypatch.setattr(loop_tools.httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    result = asyncio.run(loop_tools.search({'query': 'RAG http://127.0.0.1:1', 'source': source, 'limit': 1}))
    assert len(result['items']) == 1 and requests[0].url.scheme == 'https'
    assert requests[0].url.host in {'export.arxiv.org', 'api.crossref.org', 'en.wikipedia.org', 'api.github.com'}
