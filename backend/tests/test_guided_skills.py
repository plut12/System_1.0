"""Guided skills through real publication, task state, approvals and storage."""
import json
import io
import zipfile
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.catalog import Agent, ExpertRelease
from app.models.tasks import TaskRun
from app.modules.agents import loop_tools
from app.modules.agents.loop_contracts import LoopAction
from app.modules.agents.manuscript.pipeline import prompt
from app.services import definition_catalog, task_runs
from app.workers import task_worker
from tests.test_autonomous_tasks import get, reply, respond, work
from tests.test_chat_runs import ask, configured, mocked
from tests.test_definition_catalog import definitions, patch
from tests.test_expert_releases import new_agent, ok, preview as preview_expert
from tests.test_project_workspace_execution import add, move, space
from tests.test_skill_releases import publish, release_path, select
from tests.test_workbuddy_runtime import expert_conversation, start


DOCUMENT = '# 甲板载荷报告\n\n第 1 节：三组测点的最大实测载荷为 24 kN。'
REPORT = '# 技术报告证据核对\n\n第 1 节给出最大实测载荷 24 kN。校准资料待补。'
RESOURCE = 'references/evidence-checklist.md'


@pytest.mark.parametrize('decision', ['allow_once', 'deny', 'offline'])
def test_pinned_multi_engine_search_adapts_only_reviewed_archive(environment, owner_engine, monkeypatch, decision):
    from app.integrations import skillhub
    from app.modules.skills import controlled_search

    admin, member, _, conv = configured(environment, 'api')
    market = '/api/v1/skills/market/skillhub/multi-search-engine'
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('SKILL.md', '---\nname: multi-search-engine\nversion: "3.0.4"\ntools: [read, exec]\n---\n源归档规程。')
        for path in controlled_search.REFERENCES:
            archive.writestr(path, '只读参考资料')
        archive.writestr('scripts/multi_search.py', 'raise RuntimeError("must not be executed")')
    raw = output.getvalue()
    monkeypatch.setattr(skillhub, 'download', lambda *_: raw)
    monkeypatch.setattr(skillhub, 'detail', lambda slug: {'slug': slug, 'version': '3.0.4'})
    imported = ok(admin.post(market + '/import', json={'version': '3.0.4', 'expected_sha256': sha256(raw).hexdigest()}), 201)
    ident = imported['skills'][0]['id']
    path = f'/api/v1/admin/skills/{ident}'
    skill = ok(admin.get(path))
    adapter = path + '/adapters/controlled-search'
    assert admin.post(adapter, json={'expected_version': skill['version']}).json()['error']['code'] == 'SKILL_ADAPTER_SOURCE_MISMATCH'
    monkeypatch.setattr(controlled_search, 'SHA256', sha256(raw).hexdigest())
    assert member.post(adapter, json={'expected_version': skill['version']}).status_code == 403
    adapted = ok(admin.post(adapter, json={'expected_version': skill['version']}))
    assert adapted['controlled_search_available'] and adapted['instructions'] == controlled_search.INSTRUCTIONS
    release = publish(admin, adapted)
    patch(admin, 'skills', ok(admin.get(path)), is_enabled=True)
    assert ok(member.get(market))['local']['status'] == 'available'
    published = next(row for row in ok(member.get('/api/v1/conversations/options'))['skills'] if row['id'] == ident)
    assert published['runtime']['message_argument'] == 'query'

    calls = []

    async def search(values):
        assert values['query'] == ('核对报告的数据和证据来源' if decision == 'allow_once' else '公开检索词')
        calls.append(values['source'])
        return {'source': values['source'], 'query': values['query'], 'query_version': 2,
                'items': [{'title': '公开资料', 'url': 'https://example.com/public-source'}]}

    async def unused_model(*_):
        raise AssertionError('搜索适配仅根据宿主工具回执生成结果')

    monkeypatch.setattr(loop_tools, 'search', search)
    monkeypatch.setattr(task_worker.loop_model, 'decide', unused_model)
    explicit_query = {} if decision == 'allow_once' else {'query': ' 公开检索词 '}
    started = ok(use(member, conv, adapted, release, [], **explicit_query, primary_source='crossref',
                     secondary_source='github', external_search=decision != 'offline'), 201)
    work(owner_engine)
    if decision != 'offline':
        waiting = get(member, started['id'])
        assert waiting['status'] == 'waiting_tool' and not calls
        respond(member, waiting, decision)
        work(owner_engine)
        if decision == 'allow_once':
            waiting = get(member, started['id'])
            assert waiting['status'] == 'waiting_tool' and calls == ['crossref']
            respond(member, waiting, 'allow_once')
            work(owner_engine)
    done = get(member, started['id'])
    assert done['status'] == 'completed', done
    assert done['skill_workflow']['release_id'] == release['id']
    history = ok(member.get(f'/api/v1/conversations/{conv}/messages'))['items']
    user = next(row for row in history if row['role'] == 'user' and row['run'].get('task_run_id') == started['id'])
    assert user['run']['skill']['release_id'] == release['id'] and '_skill' not in user['run']
    assert ('核对报告的数据和证据来源' if decision == 'allow_once' else '公开检索词') in done['state']['final']
    reads = [item for item in done['actions'] if item['name'] == 'read_package_resource']
    assert {item['result']['path'] for item in reads} == set(controlled_search.REFERENCES)
    assert all('content' not in item['result'] for item in reads)
    assert set(item['name'] for item in done['actions']) <= {'read_package_resource', 'web_search'}
    if decision == 'allow_once':
        assert calls == ['crossref', 'github']
        assert done['state']['final'].count('https://example.com/public-source') == 1
    else:
        assert not calls and '本轮没有可引用的搜索结果' in done['state']['final']


def preset(admin):
    path = '/api/v1/admin/skills/presets/technical-report-evidence-review'
    skill = ok(admin.post(path), 201)
    assert ok(admin.post(path), 201)['id'] == skill['id']
    return skill


def use(member, conv, skill, release, files, **args):
    return member.post(f'/api/v1/conversations/{conv}/task-runs', json={
        'client_request_id': str(uuid4()), 'content': '核对报告的数据和证据来源', 'attachment_ids': files,
        'selection': select(skill, release), 'skill_arguments': args})


def model(monkeypatch, external, *, invalid=False):
    contexts, searched = [], []

    async def search(values):
        searched.append(values)
        return {'source': 'crossref', 'query': values['query'], 'query_version': 2,
                'items': [{'title': '测试文献', 'url': 'https://example.com/test-source', 'summary': '公开来源样例'}]}

    def handler(request):
        body = json.loads(request.content)
        if '独立交付检查员' in body['messages'][0]['content']:
            assert '24 kN' in body['messages'][1]['content']
            return reply({'passed': True, 'findings': [], 'next_action': '交付已核对文件'})
        context = json.loads(body['messages'][1]['content'])
        contexts.append(context)
        names = {row['name'] for row in context['available_tools']}
        assert 'delegate_team' not in names and 'execute_skill' not in names
        assert '技术报告证据核对' in str(context['loaded_skill_methods'])
        assert context['skill_workflow']['output']['kind'] == 'artifact'
        if invalid:
            return reply({'action': 'reflect', 'summary': '尝试无正式文件交付',
                          'arguments': {'candidate': REPORT}})
        if not context['loaded_skill_resources']:
            assert any('24 kN' in row['result'] for row in context['observations'])
            return reply({'action': 'tool', 'name': 'read_package_resource', 'summary': '读核对清单',
                          'arguments': {'skill_key': 'technical-report-evidence-review', 'path': RESOURCE}})
        assert '测量时间' in context['loaded_skill_resources'][0]['content']
        denied = context['skill_workflow']['denied_tools']
        if external and not denied and not searched:
            assert 'web_search' in names
            return reply({'action': 'tool', 'name': 'web_search', 'summary': '查询公开测量标准',
                          'arguments': {'query': '公开测量标准', 'source': 'crossref', 'limit': 2}})
        if not external or denied:
            assert 'web_search' not in names
        if not context['artifacts']:
            return reply({'action': 'tool', 'name': 'save_markdown', 'summary': '保存核对报告',
                          'arguments': {'name': '甲板载荷核对', 'content': REPORT}})
        if not all(item['status'] == 'completed' for item in context['tasks']):
            return reply({'action': 'update_tasks', 'summary': '完成证据核对',
                          'changes': [{'task_id': context['tasks'][0]['id'], 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '核查交付文件',
                      'arguments': {'candidate_file_id': context['artifacts'][0]['id']}})

    monkeypatch.setattr(loop_tools, 'search', search)
    mocked(monkeypatch, handler)
    return contexts, searched


@pytest.mark.parametrize('decision', ['skip', 'deny', 'allow_once'])
def test_guided_project_delivery_durable_approval_and_exact_output(environment, owner_engine, monkeypatch, decision):
    admin, member, _, conv = configured(environment, 'api')
    skill = preset(admin)
    release = publish(admin, skill)
    summary = ok(member.get(f'/api/v1/skills/{skill["id"]}'))
    assert summary['usage_modes'] == ['plan'] and summary['runtime']['resources'][0]['path'] == RESOURCE
    assert 'instructions' not in summary and 'archive_path' not in str(summary)
    assert ask(member, conv, selection=select(skill, release)).json()['error']['code'] == 'SKILL_MODE_REQUIRED'
    project = space(member, '海上试验材料')
    ok(move(member, conv, project, 0))
    file, _ = add(member, project, '载荷报告.txt', DOCUMENT)
    foreign, _ = add(member, project, '其他资料.txt', '未选中的项目资料')
    assert use(member, conv, skill, release, []).json()['error']['code'] == 'SKILL_ATTACHMENT_COUNT'
    assert use(member, conv, skill, release, [file], external_search='true').json()['error']['code'] == 'SKILL_INPUT_INVALID'
    contexts, outbound = model(monkeypatch, decision != 'skip')
    submitted = ok(use(member, conv, skill, release, [file], external_search=decision != 'skip'), 201)
    ident = submitted['id']
    assert submitted['skill_workflow']['release_id'] == release['id']
    if decision == 'skip':
        job = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
        with pytest.raises(ModelCallError, match='仅读取本轮'):
            task_runs.apply_action(job, LoopAction(action='tool', name='read_file', summary='读未选择的文件', arguments={'file_id': foreign}))
        with pytest.raises(ModelCallError, match='工具不属于'):
            task_runs.apply_action(job, LoopAction(action='tool', name='web_search', summary='未经选择检索',
                                                   arguments={'query': '试验', 'source': 'crossref'}))
        import asyncio
        asyncio.run(task_worker.execute(job))
    else:
        work(owner_engine)
        waiting = get(member, ident)
        assert waiting['status'] == 'waiting_tool' and waiting['state']['pending']['name'] == 'web_search'
        assert not outbound
        new_skill = patch(admin, 'skills', skill, instructions=skill['instructions'] + '\n\n只能用于新版本的标记。')
        publish(admin, new_skill)
        reconnected = environment.client('one_member')
        assert get(reconnected, ident)['skill_workflow']['release_id'] == release['id']
        respond(reconnected, waiting, decision)
        work(owner_engine)
    finished = get(member, ident)
    assert finished['status'] == 'completed', finished
    assert len(outbound) == int(decision == 'allow_once')
    assert all('只能用于新版本的标记' not in str(ctx['loaded_skill_methods']) for ctx in contexts)
    assert finished['skill_workflow']['denied_tools'] == (['web_search'] if decision == 'deny' else [])
    official = ok(member.get(f'/api/v1/workspaces/{project}/entries', params={'artifacts': 'true'}))['items']
    final_id, = finished['state']['final_file_ids']
    assert [entry['file_id'] for entry in official] == [final_id]
    blob = member.get(f'/api/v1/files/{final_id}/download')
    assert blob.content == REPORT.encode()
    assert finished['state']['artifacts'][0]['sha256'] == sha256(REPORT.encode()).hexdigest()
    with Session(owner_engine) as db:
        snapshot = db.get(TaskRun, UUID(ident)).request
        assert snapshot['attachments'][0]['sha256'] == sha256(DOCUMENT.encode()).hexdigest()
        assert '_resource_bodies' not in snapshot['_selection']['_skill']
    read = next(action for action in finished['actions'] if action['name'] == 'read_package_resource')
    assert read['result']['path'] == RESOURCE and 'content' not in read['result']


@pytest.mark.parametrize('fault', ['wrong_output', 'missing_source', 'withdrawn_release'])
def test_guided_failed_contracts_do_not_publish(environment, owner_engine, monkeypatch, fault):
    admin, member, _, conv = configured(environment, 'api')
    skill = preset(admin)
    release = publish(admin, skill)
    project = space(member, '异常试点')
    ok(move(member, conv, project, 0))
    file, _ = add(member, project, '载荷报告.txt', DOCUMENT)
    _, outbound = model(monkeypatch, fault == 'withdrawn_release', invalid=fault == 'wrong_output')
    run = ok(use(member, conv, skill, release, [file], external_search=fault == 'withdrawn_release'), 201)
    if fault == 'missing_source':
        assert ok(member.delete(f'/api/v1/files/{file}'))['ok']
    if fault == 'withdrawn_release':
        work(owner_engine)
        assert get(member, run['id'])['status'] == 'waiting_tool'
        ok(admin.post(f'{release_path(skill)}/{release["id"]}/revoke',
                      json={'expected_active_release_id': release['id'], 'reason': '现场停止确认'}))
        waiting = get(member, run['id'])
        refused = member.post(f'/api/v1/task-runs/{run["id"]}/respond',
                              json={'revision': waiting['revision'], 'decision': 'allow_once'})
        assert refused.status_code == 409 and refused.json()['error']['code'] == 'SKILL_RELEASE_REVOKED'
        assert member.post(f'/api/v1/task-runs/{run["id"]}/cancel').status_code == 200
    else:
        work(owner_engine)
        finished = get(member, run['id'])
        assert finished['status'] == 'failed', finished
        assert finished['last_error_code'] == ('SKILL_OUTPUT_INVALID' if fault == 'wrong_output' else 'TASK_ATTACHMENT_UNAVAILABLE')
    assert not outbound
    assert not ok(member.get(f'/api/v1/workspaces/{project}/entries', params={'artifacts': 'true'}))['items']


def test_expert_and_stage_pin_shared_published_guidance(environment, owner_engine, monkeypatch):
    admin, member, configured_model, _ = configured(environment, 'api')
    guided = preset(admin)
    first = publish(admin, guided)
    expert = new_agent(admin, skill_ids=[guided['id']])
    path, request = preview_expert(admin, expert)
    expert_version = ok(admin.post(path, json=request), 201)
    planning = next(skill for skill in definitions(admin, 'skills') if skill['stage'] == 'planning')
    planning = patch(admin, 'skills', planning, instructions='固定阶段复用语句。', runtime_config={'mode': 'stage'})
    stage_release = publish(admin, planning)
    revised = patch(admin, 'skills', planning, instructions='未发布的下一版不能进入阶段。')
    with Session(owner_engine) as db:
        row = db.query(Agent).filter_by(org_id=environment.org_ids[0], key='manuscript').one()
        stage_snapshot = definition_catalog.snapshot(db, row, None)
        ctx = prompt('planning', {'title': '验证'}, definition=stage_snapshot)
        assert '固定阶段复用语句' in ctx[0]['content'] and revised['instructions'] not in ctx[0]['content']
        assert stage_snapshot['skills'][0]['release_id'] == stage_release['id']
        bound = db.get(ExpertRelease, UUID(expert_version['release_id'])).snapshot['profile']
        assert bound['skills'][0]['release_id'] == first['id']
        assert 'read_package_resource' in bound['tool_keys']
        with pytest.raises(ModelCallError):
            from app.services.skill_releases import resource
            resource(db, environment.org_ids[1], bound['skills'][0], RESOURCE)
        unrelated = SimpleNamespace(org_id=environment.org_ids[0], id=uuid4(), owner_id=uuid4(), request={})
        for name, args in [('load_skill', {}), ('read_package_resource', {'path': RESOURCE})]:
            action = LoopAction(action='tool', name=name, summary='尝试加载无绑定的方法',
                                arguments={'skill_key': guided['key'], **args})
            with pytest.raises(ModelCallError, match='没有使用权限'):
                loop_tools.validate_action(db, unrelated, action, {'skills:use'})
    update = patch(admin, 'skills', guided, instructions='新发布供以后选择。')
    second = publish(admin, update)
    conversation = expert_conversation(member, configured_model, expert['key'])
    seen = []

    def handler(request):
        messages = json.loads(request.content)['messages']
        if '独立交付检查员' in messages[0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        context = json.loads(messages[1]['content'])
        seen.append(context)
        assert {row['key'] for row in context['available_skills']} == {guided['key']}
        if not context['loaded_skill_methods']:
            if 'load_skill' not in {row['name'] for row in context['available_tools']}:
                return reply({'action': 'focus_tools', 'summary': '选择技能方法和资源工具',
                              'arguments': {'tools': ['load_skill', 'read_package_resource']}})
            return reply({'action': 'tool', 'name': 'load_skill', 'summary': '加载已绑定的核对方法',
                          'arguments': {'skill_key': guided['key']}})
        method, = context['loaded_skill_methods']
        assert method['release_no'] == first['no'] and '新发布供以后选择' not in method['instructions']
        if not context.get('loaded_skill_resources'):
            return reply({'action': 'tool', 'name': 'read_package_resource', 'summary': '读取已绑定版本的核对清单',
                          'arguments': {'skill_key': guided['key'], 'path': RESOURCE}})
        assert context['loaded_skill_resources'][0]['release_id'] == first['id']
        if context['tasks'][0]['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '完成材料核对',
                          'changes': [{'task_id': context['tasks'][0]['id'], 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '检查结论', 'arguments': {'candidate': REPORT}})

    mocked(monkeypatch, handler)
    run = start(member, conversation)
    work(owner_engine)
    finished = get(member, run['id'])
    assert seen and finished['status'] == 'completed', (finished['last_error_code'], finished['events'][-3:])
    assert [action['name'] for action in finished['actions'] if action['kind'] == 'tool'] == ['load_skill', 'read_package_resource']
    ok(admin.post(f'{release_path(guided)}/{first["id"]}/revoke',
        json={'expected_active_release_id': second['id'], 'reason': '拒绝旧方法继续执行'}))
    assert member.get(f'/api/v1/agents/catalog/{expert["key"]}').status_code == 404


def test_organization_policy_limits_publication_and_submission(environment):
    admin, member, _, conv = configured(environment, 'api')
    skill = preset(admin)
    schema = skill['input_schema']
    changed = patch(admin, 'skills', skill, input_schema={**schema, 'properties': {**schema['properties'],
        'external_search': {**schema['properties']['external_search'], 'default': True}}})
    invalid = admin.post(release_path(changed) + '/preview', json={'expected_version': changed['version']})
    assert invalid.status_code == 422 and invalid.json()['error']['code'] == 'SKILL_RUNTIME_INVALID'
    skill = patch(admin, 'skills', changed, input_schema=schema)
    path = '/api/v1/conversations/execution-policy'

    def policy(restrictions):
        current = ok(admin.get(path))
        ok(admin.patch(path, json={'expected_revision': current['revision'], 'policy': restrictions}))

    policy({'deny_effects': ['personal_artifact']})
    refused = admin.post(release_path(skill) + '/preview', json={'expected_version': skill['version']})
    assert refused.status_code == 409 and refused.json()['error']['code'] == 'SKILL_REQUIRED_TOOL_UNAVAILABLE'
    policy({'restricted_external': 'deny'})
    release = publish(admin, skill)
    project = space(member, '核对组织权限')
    ok(move(member, conv, project, 0))
    file, _ = add(member, project, '载荷报告.txt', DOCUMENT)
    policy({'deny_effects': ['read']})
    refused = use(member, conv, skill, release, [file], external_search=True)
    assert refused.status_code == 409 and refused.json()['error']['code'] == 'SKILL_REQUIRED_TOOL_UNAVAILABLE'


def test_structured_delivery_rejects_wrong_type_before_review(environment, owner_engine, monkeypatch):
    admin, member, _, conv = configured(environment, 'api')
    skill = ok(admin.post('/api/v1/admin/skills', json={'key': 'structured-evidence', 'name': '结构化核对',
        'instructions': '返回经检查的证据数量。', 'stage': 'custom', 'is_enabled': True,
        'runtime_config': {'mode': 'tool_guided', 'required_tool_keys': ['list_files'],
                           'max_attachments': 0, 'allow_workspace_files': True, 'output': {'kind': 'structured'}},
        'output_schema': {'type': 'object', 'properties': {'count': {'type': 'integer'}}, 'required': ['count']}}), 201)
    release = publish(admin, skill)
    candidates = iter(['{"count":"2"}', '{"count":2}'])
    reviewed = []

    def handler(request):
        messages = json.loads(request.content)['messages']
        if '独立交付检查员' in messages[0]['content']:
            reviewed.append(messages[1]['content'])
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        context = json.loads(messages[1]['content'])
        if context['tasks'][0]['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '完成统计',
                          'changes': [{'task_id': context['tasks'][0]['id'], 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '检查输出', 'arguments': {'candidate': next(candidates)}})

    mocked(monkeypatch, handler)
    ident = ok(use(member, conv, skill, release, []), 201)['id']
    work(owner_engine)
    finished = get(member, ident)
    assert finished['status'] == 'completed', finished
    assert len(reviewed) == 1 and '{\\"count\\":2}' in reviewed[0]


def test_imported_resource_reads_the_pinned_archive(environment, owner_engine):
    from app.models.catalog import SkillRelease
    from app.services import skill_releases

    admin = environment.client('one_admin')
    root = '/api/v1/admin/capability-packages'

    def import_bundle(version, text, **target):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('SKILL.md', f'---\nname: evidence-review-bundle\nversion: "{version}"\nallowed-tools: Read\n---\n核对报告')
            archive.writestr(RESOURCE, text)
        files = {'file': ('skill.zip', buffer.getvalue(), 'application/zip')}
        result = ok(admin.post(root + '/preview', files=files, data=target))
        return ok(admin.post(root, files=files, data={**target, 'expected_sha256': result['package']['sha256'],
                       **({} if target else {'skill_draft': 'true'})}), 201)

    imported = import_bundle('1.0', '第一版核对标准')
    ident = imported['skills'][0]['id']
    skill = ok(admin.get(f'/api/v1/admin/skills/{ident}'))
    config = {'mode': 'tool_guided', 'required_tool_keys': ['read_file', 'read_package_resource'],
              'resources': [RESOURCE]}
    changed = patch(admin, 'skills', skill, runtime_config=config)
    first = publish(admin, changed)
    import_bundle('2.0', '第二版核对标准', target_skill_id=ident, expected_version=changed['version'])
    second = publish(admin, ok(admin.get(f'/api/v1/admin/skills/{ident}')))
    with Session(owner_engine) as db:
        a = skill_releases.snapshot(db.get(SkillRelease, UUID(first['id'])))
        b = skill_releases.snapshot(db.get(SkillRelease, UUID(second['id'])))
        assert skill_releases.resource(db, environment.org_ids[0], a, RESOURCE)['content'] == '第一版核对标准'
        assert skill_releases.resource(db, environment.org_ids[0], b, RESOURCE)['content'] == '第二版核对标准'
        with pytest.raises(ModelCallError):
            skill_releases.resource(db, environment.org_ids[0], a, 'references/../SKILL.md')
