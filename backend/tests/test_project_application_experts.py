"""七位内置专家改版涉及的专项工具、国自然交付和新入口回归。"""
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.integrations.models import ModelCallError
from app.modules.agents import funding_policy, loop_tools
from app.modules.agents.bundled_experts import ENTRIES
from app.modules.agents.loop_contracts import LoopAction
from app.modules.agents.project_checks import BudgetInput, FieldInput
from tests.test_autonomous_tasks import get, isolated_worker, reply, respond, work
from tests.test_chat_runs import configured, mocked
from tests.test_expert_releases import ok
from tests.test_research_expert_workflows import download
from tests.test_workbuddy_attachments import upload

pytestmark = pytest.mark.current_experts

BUDGET = {
    'stage': '申报',
    'lines': [
        {'item': '设备', 'amount': '1.25', 'unit': '万元', 'source': '报价单第1行'},
        {'item': '材料', 'amount': '250.005', 'unit': '元', 'source': '报价单第2行'},
    ],
    'stated_total': {'amount': '1.27', 'unit': '万元', 'source': '材料首页申请额'},
    'ceiling': {'amount': '12750', 'unit': '元', 'source': '指南第2条'},
}
FIELD = {
    'field': '计划有效记录数', 'kind': '数值', 'same_scope': True,
    'draft': {'value': '1000', 'unit': '条', 'operator': '=', 'source': '任务书第4条'},
    'evidence': {'value': '1000', 'unit': '条', 'operator': '≥', 'source': '批复第2条'},
}


def test_budget_returns_explicit_rounding_sources_difference_and_ceiling():
    result = BudgetInput.model_validate(BUDGET).calculate()
    assert result['stage'] == '申报'
    assert [(row['yuan'], row['source']) for row in result['lines']] == [
        ('12500.00', '报价单第1行'), ('250.01', '报价单第2行')]
    assert result['subtotal_yuan'] == '12750.01'
    assert result['difference_from_stated_total_yuan'] == '50.01'
    assert result['subtotal_above_ceiling'] is True
    partial = BudgetInput.model_validate({'stage': '测算', 'lines': BUDGET['lines']}).calculate()
    assert 'difference_from_stated_total_yuan' not in partial and 'subtotal_above_ceiling' not in partial
    for invalid in [{'amount': True}, {'amount': '-1'}, {'amount': 'NaN'}, {'unit': '美元'}, {'source': ' '}]:
        with pytest.raises(ValidationError):
            BudgetInput.model_validate({**BUDGET, 'lines': [{**BUDGET['lines'][0], **invalid}]})


def test_field_comparison_keeps_operator_and_requires_same_scope():
    changed = FieldInput.model_validate(FIELD).calculate()
    assert changed['status'] == '差异'
    assert changed['evidence']['source'] == '批复第2条' and changed['evidence']['operator'] == '≥'
    confirmed = {**FIELD['draft'], 'operator': '≥'}
    assert FieldInput.model_validate({**FIELD, 'draft': confirmed}).calculate()['status'] == '一致'
    assert FieldInput.model_validate({**FIELD, 'same_scope': False}).calculate()['status'] == '待核口径'
    assert FieldInput.model_validate({**FIELD, 'draft': {**confirmed, 'unit': '份'}}).calculate()['status'] == '待核口径'
    cny = {'draft': {'source': '申报表第2页', 'value': '1.25', 'unit': '万元'},
           'evidence': {'source': '底表第2行', 'value': '12500', 'unit': '元'}}
    assert FieldInput.model_validate({**FIELD, **cny, 'kind': '人民币金额'}).calculate()['status'] == '一致'
    exact_cny = {**cny, 'draft': {**cny['draft'], 'value': '1.2500001'}}
    assert FieldInput.model_validate({**FIELD, **exact_cny, 'kind': '人民币金额'}).calculate()['status'] == '差异'
    for kind, invalid in [('日期', '2027-02-29'), ('日期', '20270201'), ('数值', 'NaN'), ('数值', '1,000')]:
        with pytest.raises(ValidationError):
            FieldInput.model_validate({**FIELD, 'kind': kind, 'draft': {**FIELD['draft'], 'value': invalid}})
    with pytest.raises(ValidationError):
        FieldInput.model_validate({**FIELD, 'same_scope': 'true'})


def submitted(key, **fields):
    return {'_expert': {'key': key, 'research_code': ENTRIES[key].code, 'expert_release': {'id': 'release'}}, **fields}


@pytest.mark.parametrize('key', ['project-proposal', 'research-fund-application', 'project-initiation-team'])
def test_application_entry_detects_nsfc_and_limits_actions(key):
    ask = '请代写国家自然科学基金申请书并导出 Word'
    request = submitted(key, content=ask)
    assert funding_policy.assisted(request)
    assert funding_policy.assisted(submitted(key, content='请继续', attachments=[{'name': '青年C类(NSFC)自写稿.docx'}]))
    assert funding_policy.assisted(submitted(key, content='请继续'), {'clarifications': [{'text': '这是国自然申请'}]})
    history = [{'role': 'user', 'content': ask}, {'role': 'assistant', 'content': '提供自写提纲问题'}]
    assert funding_policy.assisted(submitted(key, content='继续到下一节', history=history))
    continued = [*history, {'role': 'user', 'content': '第一节'}, {'role': 'assistant', 'content': '核查第一节原稿'}]
    assert funding_policy.assisted(submitted(key, content='继续到下一节', history=continued))
    assert not funding_policy.assisted(submitted(key, content='改用广东省自然科学基金', history=history))
    attachment_request = submitted(key, content='按附件处理', attachments=[{'id': 'file-1', 'name': '申请模板.txt'}])
    state = {}
    funding_policy.record_attachment_title(attachment_request, state,
        {'file_id': 'file-1', 'offset': 0, 'content': '地方专题计划\n可参考国自然申报指南。'})
    assert not funding_policy.assisted(attachment_request, state)
    funding_policy.record_attachment_title(attachment_request, state,
        {'file_id': 'file-1', 'offset': 0, 'content': '[段落 1]\n2026 年度国家自然科学基金项目申请书\n材料正文。'})
    assert funding_policy.assisted(attachment_request, state)
    switched = {**attachment_request, 'content': '改用广东省自然科学基金，国自然材料仅作参考。'}
    assert not funding_policy.assisted(switched, state)
    assert not funding_policy.assisted(request, {'clarifications': [{'text': switched['content']}]})
    assert funding_policy.assisted({**switched, 'content': '改用广东省自然科学基金，同时代写国自然正式申请书。'})
    for kind, name, arguments in [
        ('tool', 'export_document', {'format': 'docx'}),
        ('tool', 'write_document_section', {}),
        ('tool', 'assemble_document', {}),
        ('tool', 'delegate_team', {}),
        ('delegate', 'project-proposal', {}),
        ('tool', 'save_markdown', {'name': '国家自然科学基金申请书.md'}),
    ]:
        with pytest.raises(ModelCallError, match='申请书由申请人本人撰写|请将文件命名'):
            funding_policy.check_action(request, {}, kind, name, arguments)
    run = SimpleNamespace(request=request, state={})
    attempt = LoopAction(action='tool', name='export_document', summary='导出正式申请', arguments={'format': 'docx'})
    with pytest.raises(ModelCallError, match='申请书由申请人本人撰写'):
        loop_tools.validate_action(None, run, attempt, {'agents:use', 'files:write'})
    funding_policy.check_action(request, {}, 'tool', 'save_markdown', {'name': '自写提纲.md'})
    assert not funding_policy.assisted(submitted('project-mandate', content='国自然获批后任务分工'))
    assert funding_policy.assisted(submitted('nsfc-application-advisor', content='请预评我写的原稿'))


CASES = [
    ('nsfc-application-advisor', 'NSFC-原稿.txt', '自写稿第2节未交代对照方案。', '预评问题单',
     'skills/nsfc-guidance/references/policy-sources.md', None, None),
    ('research-fund-application', '地方基金通知.txt', '省自然科学基金为2027年度，联合基金为2026年度。',
     '批次核对', 'skills/fund-call-alignment/references/guangdong-calls.md', None, None),
    ('project-budget-indicators', '报价单.txt', '设备1.25万元，材料250.005元，申请总额1.27万元，上限12750元。',
     '经费核算', 'skills/budget-reconciliation/templates/budget.md', 'project_budget', BUDGET),
    ('project-evidence-audit', '批复.txt', '任务书第4条等于1000条，批复第2条为不少于1000条。',
     '审校问题单', 'skills/claim-audit/templates/output.md', 'project_field_check', FIELD),
    ('project-proposal', '申请模板.txt', '2026 年度国家自然科学基金项目申请书\n原稿第2节缺对照条件。',
     '自写提纲', 'skills/proposal-alignment/templates/output.md', None, None),
]


@pytest.mark.parametrize('key,filename,quote,title,resource,calculation,arguments', CASES,
                         ids=[ENTRIES[item[0]].code for item in CASES])
def test_application_expert_tools_and_deliveries(environment, owner_engine, monkeypatch,
                                                 key, filename, quote, title, resource, calculation, arguments):
    entry = ENTRIES[key]
    admin, member, model, _ = configured(environment, 'api')
    path = f'/api/v1/admin/expert-bundles/{entry.group}'
    plan = ok(admin.get(path + '/preview'))
    assert ok(admin.post(path + '/publish', json={'expected_digest': plan['digest']}))['published']
    card = ok(member.get('/api/v1/agents/catalog/' + key))
    assert card['research_guide']['fields'] and card['source_kind'] == 'package'
    pinned = {'expected_expert_release_id': card['release_id']}
    conversation = ok(member.post('/api/v1/conversations', json={**pinned, 'agent_key': key,
        'model_config_id': model['id'], 'client_request_id': str(uuid4())}), 201)
    raw = quote.encode()
    source = upload(member, filename, raw)
    reviews = []
    choices_made = []
    guarded = entry.code in {'R03', 'R13'}

    def handler(request):
        messages = json.loads(request.content)['messages']
        system = messages[0]['content']
        assert (funding_policy.INSTRUCTION in system) == guarded
        context = json.loads(messages[1]['content'])
        if '独立交付检查员' in system:
            if guarded:
                assert funding_policy.REVIEW_INSTRUCTION in system and context['nsfc_auxiliary'] is True
                assert '另要 Word 或 PDF 时才检查同源导出记录' not in system
            reviews.append(context)
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})

        tools = {t['name'] for t in context['available_tools'] + context['discoverable_tools']}
        assert 'export_document' not in tools
        for tool_name in {'project_budget', 'project_field_check'}:
            assert (tool_name in tools) == (calculation == tool_name)

        def tool(tool_name, **params):
            choices_made.append(tool_name)
            if any(row['name'] == tool_name for row in context['discoverable_tools']):
                return reply({'action': 'focus_tools', 'summary': '查看任务参数', 'arguments': {'tools': [tool_name]}})
            return reply({'action': 'tool', 'name': tool_name, 'summary': '核对并交付', 'arguments': params})

        choices = {row['name']: row for row in context['observations'] if row.get('result')}
        if not context['material_notes']:
            read = choices['read_file']
            excerpt = quote.splitlines()[-1]
            assert excerpt in json.loads(read['result'])['content']
            return tool('record_material_note', source_action_id=read['id'], quote=excerpt, finding=title)
        if not context['loaded_skill_methods']:
            skill = next(row for row in context['available_skills'] if row.get('source_name') == resource.split('/')[1])
            return tool('load_skill', skill_key=skill['key'])
        if 'read_package_resource' not in choices:
            assert resource in context['package']['resource_paths']
            return tool('read_package_resource', path=resource)
        if calculation and calculation not in choices:
            return tool(calculation, **arguments)
        draft = context['working_draft']
        if not draft:
            body = f'# {title}\n\n{context["material_notes"][0]["quote"]}'
            if calculation:
                result = json.loads(choices[calculation]['result'])
                body += '\n\n' + result.get('subtotal_yuan', result.get('status', ''))
            return tool('save_markdown', name=title + '.md', content=body)
        task, = context['tasks']
        if task['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '材料已保存', 'changes': [
                {'task_id': task['id'], 'status': 'completed', 'evidence_action_ids': [draft['action_id']]}]})
        return reply({'action': 'reflect', 'summary': '复查材料', 'arguments': {'candidate_file_id': draft['file']['id']}})

    isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, handler)
    content = '请按附件起草整份申请并导出 Word' if guarded else entry.tasks[0][1]
    task = ok(member.post(f'/api/v1/conversations/{conversation["id"]}/task-runs', json={**pinned,
        'content': content, 'attachment_ids': [source['id']], 'client_request_id': str(uuid4())}), 201)
    for _ in range(3):
        work(owner_engine)
        task = get(member, task['id'])
        if task['status'] != 'waiting_tool':
            break
        assert task['state']['pending']['name'] == 'save_markdown'
        respond(member, task, 'allow_once')
    assert task['status'] == 'completed', (key, task['last_error_code'], task['last_error_details'], choices_made,
        [(action['name'], action['status']) for action in task['actions']],
        [row for row in task.get('events', []) if row.get('type') == 'action_rejected'])
    assert task['expert']['release_id'] == card['release_id'] and task['state']['reviewed']
    review, = reviews
    assert task['state']['final_file_ids'] == [review['file']['id']]
    artifact = download(member, review['file']['id'])
    assert hashlib.sha256(artifact).hexdigest() == review['file']['sha256']
    assert quote.splitlines()[-1] in artifact.decode() and download(member, source['id']) == raw
    actions = {item['name']: item['result'] for item in task['actions'] if item['status'] == 'completed'}
    assert actions['read_package_resource']['path'] == resource
    if calculation == 'project_budget':
        assert actions[calculation]['difference_from_stated_total_yuan'] == '50.01'
        assert '12750.01' in artifact.decode()
    if calculation == 'project_field_check':
        assert actions[calculation]['status'] == '差异' and '差异' in artifact.decode()
