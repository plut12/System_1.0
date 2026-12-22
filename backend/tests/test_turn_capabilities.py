from uuid import uuid4

from sqlalchemy.orm import Session

from tests.legacy_experts import seed_academic_experts
from tests.test_autonomous_tasks import PLAN, get, isolated_worker, reply, respond, work
from tests.test_chat_runs import ask, configured, events, mocked
from tests.test_chat_skills import bind, provider


def test_explicit_skill_search_export_in_one_ask_conversation(environment, owner_engine, monkeypatch):
    _, member, _, conv = configured(environment, 'api')
    isolated_worker(monkeypatch, environment)
    skill = next(s for s in member.get('/api/v1/skills').json() if s['key'] == 'manuscript-review')
    selection = {'kind': 'review', 'definition_id': skill['id'], 'key': skill['key'], 'version': skill['version']}
    calls = []
    provider(monkeypatch, calls, 'api')
    request_id = str(uuid4())
    reviewed = events(ask(member, conv, '检查：项目于周一完成。', selection=selection, client_request_id=request_id))[-1]['message']
    assert events(ask(member, conv, '检查：项目于周一完成。', selection=selection, client_request_id=request_id)) == [
        {'type': 'accepted', 'run_id': reviewed['id']}]
    assert ask(member, conv, '不同内容', selection=selection, client_request_id=request_id).status_code == 409
    assert reviewed['run']['skill']['id'] == skill['id']
    assert member.get('/api/v1/conversations/' + conv).json()['skill_id'] is None
    assert 'skill' not in events(ask(member, conv, '解释上一条意见'))[-1]['message']['run']
    url = f'/api/v1/conversations/{conv}/task-runs'
    async def search(args):
        assert args['query'] == '海工' and args['source'] == 'arxiv'
        return {'items': [], 'source': args['source'], 'query': args['query']}
    monkeypatch.setattr('app.modules.agents.loop_tools.search', search)
    for capability, prompt, expected in [
        ({'kind': 'tool', 'key': 'web_search', 'search_source': 'arxiv'}, '海工', 'web_search'),
        ({'kind': 'tool', 'key': 'export-docx', 'source_message_id': reviewed['id']}, '导出', 'export_document'),
    ]:
        payload = {'selection': capability, 'content': prompt, 'client_request_id': str(uuid4())}
        response = member.post(url, json=payload)
        assert response.status_code == 201, response.text
        ident = response.json()['id']
        assert member.post(url, json=payload).json()['id'] == ident
        assert member.post(url, json={**payload, 'selection': {'kind': 'tool', 'key': 'list_files'}}).status_code == 409
        work(owner_engine)
        result = get(member, ident)
        if result['status'] == 'waiting_tool':
            respond(member, result, 'allow_once')
            work(owner_engine)
            result = get(member, ident)
        assert result['status'] == 'completed', result
        assert [a['name'] for a in result['actions']] == [expected]
        if expected == 'web_search':
            assert '未找到' in result['state']['final']
        else:
            assert result['state']['artifacts'][0]['name'].endswith('.docx')
    assert member.get('/api/v1/conversations/' + conv).json()['chat_mode'] == 'ask'


def launch(member, conv, selection, prompt, **extra):
    return member.post(f'/api/v1/conversations/{conv}/task-runs', json={
        'content': prompt, 'client_request_id': str(uuid4()), 'selection': selection, **extra})


def complete(member, engine, response):
    assert response.status_code == 201, response.text
    ident = response.json()['id']
    for _ in range(5):
        work(engine)
        run = get(member, ident)
        if run['status'] != 'waiting_tool':
            assert run['status'] == 'completed', run
            return run
        respond(member, run, 'allow_once')
    raise AssertionError('任务未交付')


def test_plan_applies_chosen_child_method_to_real_attachment(environment, owner_engine, monkeypatch):
    _, member, _, conv = configured(environment, 'api')
    isolated_worker(monkeypatch, environment)
    member.patch(f'/api/v1/conversations/{conv}/mode', json={'chat_mode': 'plan'}).raise_for_status()
    agents = member.get('/api/v1/agents/catalog').json()['items']
    parent = next(a for a in agents if any(op['stage'] == 'reviewing' for op in a.get('operations', [])))
    op = next(op for op in parent['operations'] if op['stage'] == 'reviewing')
    selection = {'kind': 'review', 'key': op['key'], 'version': op['version'], 'definition_id': op['definition_id'],
                 'parent_id': parent['id'], 'parent_version': parent['version']}
    assert launch(member, conv, {**selection, 'version': op['version'] + 1}, '请审校').status_code == 409
    uploaded = member.post('/api/v1/files', files={'file': ('计划稿.txt', '原稿：检查疲劳寿命数据。'.encode(), 'text/plain')}).json()
    calls = []

    async def review(snapshot, instruction, task, context):
        calls.append((instruction, task, context))
        return {'content': '建议注明疲劳寿命的测量单位。'}

    monkeypatch.setattr('app.modules.agents.loop_model.text_call', review)
    run = complete(member, owner_engine, launch(member, conv, selection, '请审校', attachment_ids=[uploaded['id']]))
    assert [a['name'] for a in run['actions']] == ['read_file', 'execute_skill']
    assert len(calls) == 1 and '原稿：检查疲劳寿命数据。' in calls[0][2]
    assert run['capability']['parent_id'] == parent['id'] and run['state']['final'] == '建议注明疲劳寿命的测量单位。'


def test_export_prior_artifact_checks_ownership_and_actual_file(environment, owner_engine, monkeypatch):
    _, member, model, conv = configured(environment, 'api')
    isolated_worker(monkeypatch, environment)
    saved = complete(member, owner_engine, launch(member, conv, {'kind': 'tool', 'key': 'save_markdown'}, '# 校核稿\n\n实测水深为二十米。'))
    file = saved['state']['artifacts'][0]
    selected = {'kind': 'tool', 'key': 'export-docx', 'source_file_id': file['id']}
    other = member.post('/api/v1/conversations', json={'title': '另一对话', 'model_config_id': model['id']}).json()
    assert launch(member, other['id'], selected, '导出稿件').status_code == 422
    result = complete(member, owner_engine, launch(member, conv, selected, '导出稿件'))
    from io import BytesIO
    from zipfile import ZipFile
    docx = result['state']['artifacts'][0]
    download = member.get('/api/v1/files/' + docx['id'] + '/download')
    download.raise_for_status()
    with ZipFile(BytesIO(download.content)) as archive:
        assert '实测水深为二十米。' in archive.read('word/document.xml').decode()
    pdf = next(t for t in member.get('/api/v1/tools').json() if t['key'] == 'export-pdf')
    response = launch(member, conv, {**selected, 'key': 'export-pdf'}, '导出 PDF')
    if pdf['direct_available']:
        published = complete(member, owner_engine, response)['state']['artifacts'][0]
        data = member.get('/api/v1/files/' + published['id'] + '/download')
        assert data.status_code == 200 and data.content.startswith(b'%PDF-')
    else:
        assert response.status_code == 409


def test_academic_workspace_links_back_to_original_chat(environment, owner_engine):
    _, member, _, conv = configured(environment, 'api')
    from tests.test_project_workspace_execution import space, move, ok
    workspace = space(member, '专家来源项目')
    ok(move(member, conv, workspace, 0))
    with Session(owner_engine) as db, db.begin():
        seed_academic_experts(db, environment.org_ids[0])
    agent = next(a for a in member.get('/api/v1/agents/catalog').json()['items'] if a['key'] == 'academic-proposal')
    selection = {'kind': 'expert', 'key': agent['key'], 'definition_id': agent['id'], 'version': agent['version']}
    request_id = str(uuid4())
    response = launch(member, conv, selection, '研究循环载荷', client_request_id=request_id)
    assert response.status_code == 201, response.text
    run = response.json()
    assert run['status'] == 'completed'
    child_id = run['capability']['workspace_id']
    assert child_id != workspace and ok(member.get(f'/api/v1/conversations/{child_id}'))['project_workspace_id'] == workspace
    assert launch(member, conv, selection, '研究循环载荷', client_request_id=request_id).json()['capability']['workspace_id'] == child_id
    messages = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert messages[-1]['run']['capability']['workspace_id'] == child_id
    assert member.get(f'/api/v1/conversations/{child_id}').json()['source_conversation_id'] == conv
    assert member.get(f'/api/v1/conversations/{child_id}/messages').json()['items'][0]['content'] == '研究循环载荷'
    assert member.get(f'/api/v1/academic/conversations/{child_id}').json() == {'project': None}


def test_expert_chat_refuses_unapproved_tool_without_fallback(environment, owner_engine, monkeypatch):
    _, member, model, _ = configured(environment, 'api')
    isolated_worker(monkeypatch, environment)
    agent = next(a for a in member.get('/api/v1/agents/catalog').json()['items'] if a['executor_key'] == 'manuscript')
    conv = member.post('/api/v1/conversations', json={'title': '专家对话', 'agent_key': agent['key'],
                                                      'model_config_id': model['id']}).json()['id']
    assert launch(member, conv, {'kind': 'tool', 'key': 'read_file'}, '读文件').status_code == 422
    async def forbidden(args):
        raise AssertionError('拒绝后不应请求检索服务')
    monkeypatch.setattr('app.modules.agents.loop_tools.search', forbidden)
    started = launch(member, conv, {'kind': 'tool', 'key': 'web_search'}, '检索循环载荷')
    started.raise_for_status()
    work(owner_engine)
    waiting = get(member, started.json()['id'])
    assert waiting['status'] == 'waiting_tool'
    respond(member, waiting, 'deny')
    work(owner_engine)
    failed = get(member, waiting['id'])
    assert failed['status'] == 'failed' and failed['last_error_code'] == 'CAPABILITY_DENIED'
    assert [(a['name'], a['status']) for a in failed['actions']] == [('web_search', 'denied')]
    assert not failed['state']['artifacts']
    assert member.get(f'/api/v1/conversations/{conv}').json()['agent_key'] == agent['key']


def test_plan_model_receives_frozen_conversation_default(environment, owner_engine, monkeypatch):
    import json
    _, member, _, conv = configured(environment, 'api')
    isolated_worker(monkeypatch, environment)
    skill = next(s for s in member.get('/api/v1/skills').json() if s['key'] == 'manuscript-review')
    bind(member, conv, skill)
    member.patch(f'/api/v1/conversations/{conv}/mode', json={'chat_mode': 'plan'}).raise_for_status()
    contexts = []

    def planner(req):
        contexts.append(json.loads(json.loads(req.content)['messages'][1]['content']))
        return reply({'action': 'plan', 'summary': '按审校方法复核数据', 'tasks': PLAN})

    mocked(monkeypatch, planner)
    response = member.post(f'/api/v1/conversations/{conv}/task-runs', json={'content': '复核疲劳数据', 'client_request_id': str(uuid4())})
    response.raise_for_status()
    work(owner_engine)
    assert get(member, response.json()['id'])['status'] == 'waiting_plan'
    assert contexts[0]['request']['preferred_skill']['id'] == skill['id']
    method, = contexts[0]['loaded_skill_methods']
    assert method['key'] == skill['key'] and method['instructions']
