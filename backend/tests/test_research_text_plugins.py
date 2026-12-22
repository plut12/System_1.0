"""将科研专家的真实文本样例复制进夹具组织，验证最小工具范围与独立升级。"""
import shutil
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.catalog import ExpertRelease
from app.models.tasks import TaskRun
from app.modules.agents import loop_tools
from app.modules.agents.loop_contracts import LoopAction
from app.services.agent_runs import permissions
from tests.test_catalog_folders import actions, data, definitions, preview, publish
from tests.test_catalog_folders import folder as folder
from tests.test_chat_runs import configured

SAMPLES = (Path(__file__).resolve().parents[2] / 'docs' / '专家模块试配样例-2026-12-15'
           / '目录样例' / '00000000-0000-4000-8000-000000000001')
pytestmark = [
    pytest.mark.current_experts,
    pytest.mark.skipif(not SAMPLES.is_dir(), reason='当前检出未包含 docs 下的科研专家目录样例'),
]
CATALOG = '/api/v1/agents/catalog'
SHARED = 'project-source-check-text'
R06 = 'project-docs-text'
MINUTES = 'templates/minutes.md'
PRIVATE = {
    'project-mandate-text': {'mandate-map', 'target-spec'},
    'project-opening-text': {'literature-map', 'validation-plan'},
    R06: {'work-plan', 'meeting-minutes', 'change-request'},
    'project-summary-text': {'result-reconcile', 'summary-evidence'},
    'project-evidence-audit-text': {'claim-audit', 'revision-check'},
}


def _reject_attachment(member, conversation, file_id, expected_code, **selection):
    result = member.post(f'/api/v1/conversations/{conversation}/task-runs', json={
        'content': '核对材料', 'client_request_id': str(uuid4()), 'attachment_ids': [file_id], **selection})
    assert result.status_code == 422 and result.json()['error']['code'] == expected_code


def _check_text_run(member, model, card, file_id, shared, owner_engine):
    pinned = {'expected_expert_release_id': card['release_id']}
    chat = data(member.post('/api/v1/conversations', json={**pinned, 'agent_key': card['key'],
        'model_config_id': model['id'], 'client_request_id': str(uuid4())}))
    _reject_attachment(member, chat['id'], file_id, 'EXPERT_ATTACHMENT_UNSUPPORTED', **pinned)
    task = data(member.post(f'/api/v1/conversations/{chat["id"]}/task-runs', json={**pinned,
        'content': '仅核对粘贴文字。会议提出拟于周五复核，日期尚未确认。', 'client_request_id': str(uuid4())}))
    assert 'research_coverage' not in task['state']
    with Session(owner_engine) as db:
        run = db.get(TaskRun, UUID(task['id']))
        profile = run.request['_expert']
        assert profile['expert_release']['release_id'] == card['release_id']
        allowed = permissions(db, run.org_id, run.owner_id)
        tools, agents, skills = loop_tools.available(db, run.org_id, allowed, profile=profile)
        assert set(profile['tool_keys']) == {t['name'] for t in tools} == {'load_skill', 'read_package_resource'}
        assert not agents and len(skills) == len(PRIVATE[card['key']]) + 1
        linked, = [s for s in profile['skills'] if s['key'] == SHARED]
        assert linked['id'] == shared['id'] and linked['release_id'] == shared['active_release_id']
        # 工具目录之外，再验证后端也拒绝模型直接构造的文件读取动作。
        with pytest.raises(ModelCallError) as failure:
            loop_tools.validate_action(db, run, LoopAction(action='tool', name='read_file',
                summary='读取附件', arguments={'file_id': file_id}), allowed)
        assert failure.value.code == 'TASK_TOOL_ARGUMENTS'
        if card['key'] == R06:
            args = loop_tools.validate_action(db, run, LoopAction(action='tool', name='read_package_resource',
                summary='读取会议纪要模板', arguments={'path': MINUTES}), allowed)
            assert '会议纪要拟稿' in args['_resource']['content']


def test_research_text_plugins_publish_in_one_org_and_update_only_r06(environment, folder, owner_engine):
    admin, member, model, ordinary = configured(environment, 'api')
    other = environment.client('two_admin')
    folder.mkdir()
    empty = preview(admin)
    assert not empty['items'] and not empty['can_publish']
    assert data(publish(admin, empty))['published'] == 0
    for kind in ('plugins', 'skills'):
        shutil.copytree(SAMPLES / kind, folder / kind)
    plan = preview(admin)
    expected = {SHARED, *PRIVATE}
    assert plan['can_publish'] and actions(plan) == dict.fromkeys(expected, 'create')
    for item in plan['items']:
        if item['key'] != SHARED:
            assert item['skills'] == [SHARED] and not item['plugin']['blockers']
            assert set(item['plugin']['skills']) == PRIVATE[item['key']]
    assert not data(member.get(CATALOG))['items'] and SHARED not in definitions(admin, 'skills')
    assert data(publish(admin, plan))['published'] == 6
    assert not preview(other)['items'] and not data(other.get(CATALOG))['items']
    assert actions(preview(admin)) == dict.fromkeys(expected, 'unchanged')
    assert data(publish(admin, preview(admin)))['published'] == 0

    shared = definitions(admin, 'skills')[SHARED]
    runtime = data(member.get('/api/v1/skills/' + shared['id']))['runtime']
    assert runtime['required_tool_keys'] == ['read_package_resource'] and not runtime['optional_tool_keys']
    assert runtime['max_attachments'] == 0
    assert {r['path'] for r in runtime['resources']} == {'references/scope.md', 'templates/sources.md'}
    file_id = data(member.post('/api/v1/files', files={'file': ('sample.txt', b'sample', 'text/plain')}))['id']
    _reject_attachment(member, ordinary, file_id, 'SKILL_ATTACHMENT_COUNT', selection={
        'kind': 'skill', 'key': SHARED, 'definition_id': shared['id'], 'version': shared['version'],
        'release_id': shared['active_release_id']})
    cards = {card['key']: card for card in data(member.get(CATALOG))['items']}
    assert cards.keys() == PRIVATE.keys()
    for card in cards.values():
        _check_text_run(member, model, card, file_id, shared, owner_engine)

    template = folder / 'plugins' / R06 / MINUTES
    # 保留样例原有的换行符，避免 Windows 将其余内容也改为 CRLF。
    original = template.read_bytes().decode('utf-8')
    revised = original.replace('会议纪要拟稿', '会议纪要待核稿', 1)
    assert revised != original
    template.write_bytes(revised.encode('utf-8'))
    update = preview(admin)
    assert actions(update) == {**dict.fromkeys(expected, 'unchanged'), R06: 'update'}
    assert data(publish(admin, update))['published'] == 1
    current = {card['key']: card for card in data(member.get(CATALOG))['items']}
    assert {key for key in cards if cards[key]['release_id'] != current[key]['release_id']} == {R06}
    assert definitions(admin, 'skills')[SHARED]['active_release_id'] == shared['active_release_id']
    with Session(owner_engine) as db:
        for card, text in ((cards[R06], original), (current[R06], revised)):
            profile = db.get(ExpertRelease, UUID(card['release_id'])).snapshot['profile']
            assert profile['package']['resources'][MINUTES] == text
