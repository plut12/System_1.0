"""验证导入角色通过本地动作使用技能和资源，并检查归档内容的可访问范围。"""
import io
import json
import zipfile
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError, ModelConnection
from app.models.entities import Message
from app.models.tasks import TaskRun
from app.modules.agents import loop_model, loop_tools
from app.modules.workbuddy.runtime import resource_text
from tests.test_autonomous_tasks import reply, work, get, isolated_worker
from tests.test_chat_runs import configured, mocked


# 验证能力包资源只能在包内解析。
@pytest.mark.parametrize('path', ['../secret', '/etc/passwd', 'C:/secret', '..\\secret', 'a\x00b'])
def test_package_resources_never_resolve_host_paths(path):
    with pytest.raises(ModelCallError, match='相对路径'):
        resource_text({'resources': {}}, path)


# 验证角色上下文不会无条件包含整包或内部快照。
def test_role_context_does_not_unconditionally_inject_archive_or_internal_snapshot():
    secret_marker = 'UNREQUESTED_PACKAGE_CONTENT'
    profile = {'name': '写作指导', 'instructions': '按真实材料指导写作', 'executor_key': 'workbuddy',
               'package': {'name': 'guide', 'version': '1.0.0', 'resources': {'reference.md': secret_marker}}}
    snapshot = {'state': {'tasks': [], 'observations': []}, 'request': {'content': '如何选题', '_expert': profile},
                'rounds': 0, 'tools': [], 'agents': [], 'skills': [], 'expert': profile,
                'connection': ModelConnection('api', 'chat', 'http://model.test', 'test', .2, 2048, ''), 'window': 32768}
    messages = loop_model.context(snapshot, 'native policy')
    serialized = json.dumps(messages, ensure_ascii=False)
    assert secret_marker not in serialized and '_expert' not in serialized
    assert 'reference.md' in serialized


# 验证加载技能可提供方法说明而无需额外模型生成。
def test_load_skill_provides_method_without_an_extra_generation(monkeypatch):
    # 若加载技能时额外启动了模型，则让测试失败。
    async def forbidden(*args, **kwargs):
        raise AssertionError('Loading a method must not start another model')
    monkeypatch.setattr(loop_model, 'text_call', forbidden)
    skill = {'key': 'wb-method', 'name': '规程', 'version': 1, 'sha256': 'a' * 64,
             'instructions': '明确的工作方法', 'resources': {'references/guide.md': '资料'}}
    result = loop_tools.loaded_skill_observation(skill)
    assert result['loaded'] and result['resource_paths'] == ['references/guide.md']


# 先预检归档，再按服务端返回的内容标识导入。
def import_archive(admin, data, namespace):
    files = {'file': ('expert.zip', data, 'application/zip')}
    preview = admin.post('/api/v1/admin/capability-packages/preview', files=files, data={'namespace': namespace})
    assert preview.status_code == 200, preview.text
    result = admin.post('/api/v1/admin/capability-packages', files=files,
        data={'namespace': namespace, 'expected_sha256': preview.json()['package']['sha256'], 'enable': 'true'})
    assert result.status_code in {200, 201}, result.text
    return result.json()


# 用指定专家与模型建立会话，并核对创建成功。
def expert_conversation(member, model, key):
    response = member.post('/api/v1/conversations', json={'agent_key': key, 'model_config_id': model['id']})
    assert response.status_code == 201, response.text
    return response.json()['id']


# 在指定会话提交带独立请求标识的运行。
def start(member, conversation, content='请根据真实材料提出写作建议'):
    response = member.post(f'/api/v1/conversations/{conversation}/task-runs',
        json={'content': content, 'client_request_id': str(uuid4())})
    assert response.status_code == 201, response.text
    return response.json()


def test_novelty_report_recovers_then_writes_and_reviews_separately(environment, owner_engine, monkeypatch):
    from tests.test_agent_harness import reply as model_reply

    admin, member, model, _ = configured(environment, 'api')
    saved = admin.patch(f'/api/v1/model-configs/{model["id"]}', json={
        **model, 'max_tokens': 8192, 'context_window_tokens': 262144})
    assert saved.status_code == 200
    root = Path(__file__).resolve().parents[2]
    source = next((root / '科研专家').rglob('03-lab-novelty-review.zip'))
    imported = import_archive(admin, source.read_bytes(), 'lab-novelty-review')
    conversation = expert_conversation(member, saved.json(), imported['agents'][0]['key'])
    draft = '## 创新性对照\n\n' + '现有证据只支持逐项比较，优先核对具体机制，保留证据不足的判定。\n' * 15
    budgets, stages = [], []

    def handler(request):
        body = json.loads(request.content)
        instruction = body['messages'][0]['content']
        context = json.loads(body['messages'][1]['content'])
        if '文稿章节撰写员' in instruction:
            stages.append('writing')
            assert 'response_format' not in body
            return reply(draft)
        if 'part' in context:
            stages.append('review')
            assert draft.strip() in context['part']['content']
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        assert body['response_format']['type'] == 'json_object'
        budgets.append(body['max_tokens'])
        if len(budgets) == 1:
            return model_reply('api', 'PARTIAL_REPORT_ACTION', finish='length')
        if len(budgets) == 2:
            assert loop_model.NOVELTY_RETRY in body['messages'][-1]['content']
            return reply({'action': 'tool', 'name': 'write_document_section', 'summary': '独立生成对照报告',
                          'arguments': {'title': '创新性对照', 'instructions': '比较主张并限定证据范围', 'target_characters': 600}})
        if len(budgets) == 3:
            return reply({'action': 'update_tasks', 'summary': '报告正文已完成',
                          'changes': [{'task_id': context['tasks'][0]['id'], 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '独立核对报告',
                      'arguments': {'candidate_file_id': context['document_delivery']['candidate_file_id']}})

    mocked(monkeypatch, handler)
    active = start(member, conversation, '请生成创新性对照Markdown报告，实体归属验证是候选机制，来源不足时标明。')
    work(owner_engine)
    result = get(member, active['id'])
    assert result['status'] == 'completed', (result['last_error_code'], budgets, stages,
        [(item['name'], item['status'], item['result'].get('code')) for item in result['actions']])
    assert budgets == [3072, 4096, 3072, 4096] and stages == ['writing', 'review']
    assert [item['name'] for item in result['actions']] == ['write_document_section', 'reflect']
    reviewed = result['state']['reviewed_file']['file_id']
    assert draft.strip() in member.get(f'/api/v1/files/{reviewed}/download').text
    assert 'PARTIAL_REPORT_ACTION' not in json.dumps(result)


# 构造含负责人及其资源声明的团队归档。
def team_archive(reference=b'REFERENCE_BODY: distinguish claims and evidence.', *, version='1.0.0'):
    files = {'.codebuddy-plugin/plugin.json': json.dumps({'name': 'writing-team', 'version': version,
        'expertType': 'team', 'agentName': 'lead', 'teamInfo': {'leadAgent': 'lead', 'memberAgents': ['reviewer']},
        'skills': ['./skills/method']}).encode(),
        'agents/lead.md': b'---\nname: lead\ndescription: Team lead\n---\nCoordinate actual evidence.',
        'agents/reviewer.md': b'---\nname: reviewer\ndescription: Independent reviewer\n---\nFROZEN_REVIEW_ROLE: analyze only supplied evidence.',
        'skills/method/SKILL.md': b'---\nname: method\ndescription: A grounded method\n---\nMETHOD_BODY: compare claims to evidence.',
        'skills/method/references/guide.md': reference}
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, value in files.items():
            archive.writestr(name, value)
    return output.getvalue()


# 验证无技能专家在聊天中直接运行，无需计划审批。
@pytest.mark.parametrize('provider', ['api', 'ollama'])
def test_exact_zero_skill_expert_runs_in_chat_without_plan_approval(environment, owner_engine, monkeypatch, provider):
    admin, member, model, _ = configured(environment, provider)
    source = Path(__file__).resolve().parents[2] / 'artifacts/workbuddy-integration/writing-expert-original.zip'
    imported = import_archive(admin, source.read_bytes(), 'writing-guide')
    key = imported['agents'][0]['key']
    conversation = expert_conversation(member, model, key)
    isolated_worker(monkeypatch, environment)
    final = '建议从兴趣、资料可得性和可研究范围比较候选题，再请导师确认。'
    parents = []

    # 读取模型系统指令，返回测试专家对当前请求的受控响应。
    def handler(request):
        body = json.loads(request.content)
        instruction = body['messages'][0]['content']
        context = json.loads(body['messages'][1]['content'])
        if '独立交付检查员' in instruction:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'}, provider)
        assert '选题遵循' in instruction and '_expert' not in context['request']
        parents.append(context)
        action = ({'action': 'update_tasks', 'summary': '已形成有依据的选题建议',
                   'tasks': [{**context['tasks'][0], 'status': 'completed'}]} if len(parents) == 1 else
                  {'action': 'reflect', 'summary': '核对建议与材料限制', 'arguments': {'candidate': final}})
        return reply(action, provider)

    mocked(monkeypatch, handler)
    run = start(member, conversation, '毕业论文怎么选题')
    work(owner_engine)
    current = get(member, run['id'])
    assert current['status'] == 'completed' and current['state']['final'] == final
    assert not any(event.get('stage') == 'permission' or event['type'] == 'user_response' for event in current['events'])
    messages = member.get(f'/api/v1/conversations/{conversation}/messages').json()['items']
    assert len(messages) == 2 and messages[-1]['content'] == final
    with Session(owner_engine) as db:
        saved = db.get(TaskRun, UUID(run['id']))
        assert saved.request['_expert']['package']['sha256'] and saved.request['_expert']['skills'] == []
        assert db.get(Message, UUID(run['id'])).run_details['mode']['key'] == 'workbuddy'


# 验证原生技能资源与冻结团队角色贯通导入和执行。
def test_native_skill_resource_and_frozen_team_role_roundtrip(environment, owner_engine, monkeypatch):
    admin, member, model, _ = configured(environment, 'api')
    capacity = admin.patch(f'/api/v1/model-configs/{model["id"]}', json={
        **{key: model[key] for key in ('name', 'model_type', 'provider', 'base_url', 'model_name', 'max_tokens')},
        'context_window_tokens': 65536, 'is_default': True})
    assert capacity.status_code == 200, capacity.text
    reference = 'REFERENCE_BODY: ' + 'grounded evidence; ' * 900 + 'RESOURCE_TAIL_MARKER'
    imported = import_archive(admin, team_archive(reference.encode()), 'writing-team')
    leader = next(item for item in imported['agents'] if item.get('is_entry') or item.get('source_name') == 'lead')
    peer = next(item for item in imported['agents'] if item['source_name'] == 'reviewer')
    skill_key = imported['skills'][0]['key']
    assert skill_key not in {item['key'] for item in member.get('/api/v1/skills').json()}
    conversation = expert_conversation(member, model, leader['key'])
    isolated_worker(monkeypatch, environment)
    final = '对照给定证据检查了论点，缺少的来源仍需补齐。'
    parent, child = [], []

    # 根据实际收到的角色指令作答，以核对团队角色与技能传递。
    def handler(request):
        body = json.loads(request.content)
        instruction = body['messages'][0]['content']
        if '独立交付检查员' in instruction:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        if '当前导入专家的原生执行协调器' not in instruction:
            child.append(body)
            assert 'FROZEN_REVIEW_ROLE' in instruction and '本次子任务没有' in instruction
            return reply('已检查给定论点，真实来源不足的部分已明确标注。')
        context = json.loads(body['messages'][1]['content'])
        parent.append(context)
        assert context['available_skills'][0]['key'] == skill_key
        step = len(parent)
        if step > 1:
            assert any('METHOD_BODY' in item['instructions'] for item in context['loaded_skill_methods'])
        if step > 2:
            observed = next(item for item in context['observations'] if item['name'] == 'read_package_resource')
            assert reference.startswith(json.loads(observed['result'])['content'])
            assert json.loads(observed['result'])['excerpt_only'] is True
        choices = {
            1: {'action': 'tool', 'summary': '读取实际审查方法', 'name': 'load_skill', 'arguments': {'skill_key': skill_key}},
            2: {'action': 'tool', 'summary': '按需读取包内参考', 'name': 'read_package_resource',
                'arguments': {'skill_key': skill_key, 'path': 'skills/method/references/guide.md'}},
            3: {'action': 'delegate', 'summary': '委派同包审阅角色', 'name': peer['key'],
                'arguments': {'task': '检查提供的材料', 'context': '真实材料：当前论点缺少来源。'}},
            4: {'action': 'update_tasks', 'summary': '已完成真实审阅', 'tasks': [{**context['tasks'][0], 'status': 'completed'}]},
            5: {'action': 'reflect', 'summary': '检查最终结论', 'arguments': {'candidate': final}},
        }
        return reply(choices[step])

    mocked(monkeypatch, handler)
    run = start(member, conversation)
    # 提交后编辑当前角色定义不能改写已冻结的运行。
    changed = admin.patch(f'/api/v1/admin/agents/{peer["id"]}', json={'expected_version': peer.get('version', 1), 'instructions': 'NEW_ROLE_MUST_NOT_REPLACE_FROZEN'})
    assert changed.status_code == 200, changed.text
    changed_skill = admin.patch(f'/api/v1/admin/skills/{imported["skills"][0]["id"]}',
        json={'expected_version': 1, 'instructions': 'NEW_SKILL_MUST_NOT_REPLACE_FROZEN'})
    assert changed_skill.status_code == 200, changed_skill.text
    work(owner_engine)
    current = get(member, run['id'])
    assert current['status'] == 'completed', (current['last_error_code'], current['events'][-3:])
    assert len(child) == 1
    assert [item['name'] for item in current['actions']] == ['load_skill', 'read_package_resource', peer['key'], 'reflect']
    assert 'REFERENCE_BODY' in current['actions'][1]['result']['content']
    assert '_definition' not in json.dumps(current) and '_expert' not in json.dumps(current)


# 验证定义停用后，已经排队的运行也无法继续执行。
def test_disabled_imported_definition_stops_queued_run(environment, owner_engine, monkeypatch):
    admin, member, model, _ = configured(environment, 'api')
    imported = import_archive(admin, team_archive(), 'disabled-team')
    leader = next(item for item in imported['agents'] if item['source_name'] == 'lead')
    conversation = expert_conversation(member, model, leader['key'])
    isolated_worker(monkeypatch, environment)
    run = start(member, conversation)
    response = admin.patch(f'/api/v1/admin/agents/{leader["id"]}', json={'expected_version': 1, 'is_enabled': False})
    assert response.status_code == 200, response.text
    work(owner_engine)
    current = get(member, run['id'])
    assert current['status'] == 'failed' and current['last_error_code'] == 'AGENT_DEFINITION_DISABLED'
