"""Exercise discovery and dependency recipes through published versions and real task snapshots."""
import json
from io import BytesIO
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.tasks import TaskRun
from app.modules.agents import loop_tools
from app.modules.agents.loop_contracts import LoopAction
from tests.test_autonomous_tasks import PLAN, create, get, reply, respond, setup, work
from tests.test_chat_runs import mocked
from tests.test_definition_catalog import patch
from tests.test_expert_releases import ok
from tests.test_skill_releases import publish, release_path


def text_skill(admin, key, body, config=None):
    return ok(admin.post('/api/v1/admin/skills', json={'key': key, 'name': key, 'instructions': body,
              'is_enabled': True, 'discovery_config': config}), 201)


def opt(member, skill, enabled=True, expected=200):
    return ok(member.put(f'/api/v1/skills/{skill["id"]}/preference', json={'auto_enabled': enabled}), expected)


def test_discovery_filters_caps_and_pins_candidates(environment, owner_engine):
    admin, member, _, conv = setup(environment)
    matches = []
    for index in range(6):
        skill = text_skill(admin, f'evidence-{index}', f'固定版本 {index}', {'mode': 'suggested', 'terms': ['载荷核对', '甲板']})
        matches.append((skill, publish(admin, skill)))
        if index != 5:
            assert opt(member, skill)['auto_enabled']
    manual = text_skill(admin, 'only-manual', '不能自动加载')
    publish(admin, manual)
    assert opt(member, manual, expected=409)['error']['code'] == 'SKILL_AUTO_UNAVAILABLE'

    run = create(member, conv, '请做甲板载荷核对')
    skill, release = matches[0]
    newer = publish(admin, patch(admin, 'skills', skill, instructions='更新后规程'))
    with Session(owner_engine) as db:
        row = db.get(TaskRun, UUID(run['id']))
        candidates = row.request['_auto_skill_candidates']
        assert [item['key'] for item in candidates] == [f'evidence-{i}' for i in range(4)]
        assert sum(len(item['instructions'].encode()) for item in candidates) <= 16000
        for wrong in ({}, {'release_id': newer['id']}, {'release_id': str(uuid4())}):
            action = LoopAction(action='tool', name='load_skill', summary='加载', arguments={'skill_key': skill['key'], **wrong})
            with pytest.raises(ModelCallError, match='冻结的自动候选'):
                loop_tools.validate_action(db, row, action, {'skills:use'})
        action = LoopAction(action='tool', name='load_skill', summary='加载',
                            arguments={'skill_key': skill['key'], 'release_id': release['id']})
        assert loop_tools.validate_action(db, row, action, {'skills:use'})['_skill']['instructions'] == '固定版本 0'
        opt(member, skill, False)
        with pytest.raises(ModelCallError, match='授权已取消'):
            loop_tools.validate_action(db, row, action, {'skills:use'})
    ok(member.post(f'/api/v1/task-runs/{run["id"]}/cancel'))
    cold = create(member, conv, '请说明黄海潮汐')
    with Session(owner_engine) as db:
        assert db.get(TaskRun, UUID(cold['id'])).request['_auto_skill_candidates'] == []


def test_dependency_keeps_original_version_and_rejects_cycles(environment, owner_engine):
    admin, member, _, conv = setup(environment)
    mother = text_skill(admin, 'method-base', '固定依赖初版')
    first = publish(admin, mother)
    child = text_skill(admin, 'method-child', '主规程', {'dependencies': [{'skill_id': mother['id']}]})
    selected = publish(admin, child)
    mother = patch(admin, 'skills', mother, instructions='更新后的依赖')
    newer = publish(admin, mother)
    cycle = patch(admin, 'skills', mother, discovery_config={'dependencies': [{'skill_id': child['id']}]})
    rejected = admin.post(release_path(cycle) + '/preview', json={'expected_version': cycle['version']})
    assert rejected.status_code == 422 and rejected.json()['error']['code'] == 'SKILL_DEPENDENCY_CYCLE'
    from tests.test_skill_releases import select
    selection = select(child, selected)

    def launch():
        return member.post(f'/api/v1/conversations/{conv}/task-runs', json={'content': '核对来源',
            'client_request_id': str(uuid4()), 'selection': selection})

    run = ok(launch(), 201)
    with Session(owner_engine) as db:
        saved = db.get(TaskRun, UUID(run['id'])).request['_selection']['_skill']
        assert first['id'] in saved['_dependencies_used']
        assert '固定依赖初版' in saved['instructions'] and '更新后的依赖' not in saved['instructions']
    ok(member.post(f'/api/v1/task-runs/{run["id"]}/cancel'))
    ok(admin.post(f'{release_path(mother)}/{first["id"]}/revoke', json={'expected_active_release_id': newer['id'], 'reason': '依赖失效'}))
    assert launch().json()['error']['code'] == 'SKILL_DEPENDENCY_UNAVAILABLE'


def test_same_source_deduplicates_across_namespaces_and_requires_upgrade(environment):
    admin = environment.client('one_admin')
    endpoint = '/api/v1/admin/capability-packages'

    def bundle(version, instructions):
        buffer = BytesIO()
        with ZipFile(buffer, 'w') as archive:
            archive.writestr('SKILL.md', f'---\nname: source-checklist\nversion: "{version}"\n---\n{instructions}')
        return {'file': ('checklist.zip', buffer.getvalue(), 'application/zip')}

    initial = bundle('1.0', '核对第一版清单。')
    other = bundle('2.0', '核对更新后的清单。')
    preview = ok(admin.post(endpoint + '/preview', files=initial, data={'namespace': 'checklist-a'}))
    published_import = ok(admin.post(endpoint, files=initial, data={'namespace': 'checklist-a',
        'expected_sha256': preview['package']['sha256'], 'skill_draft': 'true'}), 201)
    skill_id = published_import['skills'][0]['id']
    replay = ok(admin.post(endpoint, files=initial, data={'namespace': 'checklist-b',
        'expected_sha256': preview['package']['sha256'], 'skill_draft': 'true'}), 201)
    assert replay['reused'] and replay['skills'][0]['id'] == skill_id
    next_preview = ok(admin.post(endpoint + '/preview', files=other, data={'namespace': 'checklist-b'}))
    assert next_preview['source_match']['skill_id'] == skill_id and next_preview['source_match']['upgrade_available']
    data = {'namespace': 'checklist-b', 'expected_sha256': next_preview['package']['sha256']}
    conflict = admin.post(endpoint, files=other, data=data)
    assert conflict.status_code == 409 and conflict.json()['error']['code'] == 'CAPABILITY_SKILL_SOURCE_CONFLICT'
    upgraded = ok(admin.post(endpoint + '/preview', files=other, data={'target_skill_id': skill_id,
        'expected_version': next_preview['source_match']['expected_version']}))
    assert upgraded['update_target']['id'] == skill_id and upgraded['update_target']['changed_text_files'] == 1


def test_worker_loads_only_the_frozen_preference_match(environment, owner_engine, monkeypatch):
    admin, member, _, conv = setup(environment)
    method = text_skill(admin, 'evidence-first', '按原始测点核对。', {'mode': 'suggested', 'terms': ['甲板载荷']})
    first = publish(admin, method)
    opt(member, method)
    run = create(member, conv, '核对甲板载荷')
    publish(admin, patch(admin, 'skills', method, instructions='仅适用于新任务。'))

    def handler(request):
        messages = json.loads(request.content)['messages']
        if '独立交付检查员' in messages[0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        context = json.loads(messages[1]['content'])
        candidate, = context['available_skills']
        assert candidate['release_id'] == first['id']
        if not context['tasks']:
            return reply({'action': 'plan', 'summary': '按测点核对', 'tasks': PLAN})
        if not context['loaded_skill_methods']:
            if 'load_skill' not in {tool['name'] for tool in context['available_tools']}:
                return reply({'action': 'focus_tools', 'summary': '加载方法能力', 'arguments': {'tools': ['load_skill']}})
            return reply({'action': 'tool', 'name': 'load_skill', 'summary': '使用发布方法',
                          'arguments': {'skill_key': method['key'], 'release_id': first['id']}})
        assert context['loaded_skill_methods'][0]['instructions'] == '按原始测点核对。'
        if context['tasks'][0]['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '完成核对',
                          'changes': [{'task_id': 'research', 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '核查结果', 'arguments': {'candidate': '需根据原始测点记录确认载荷。'}})

    mocked(monkeypatch, handler)
    work(owner_engine)
    respond(member, get(member, run['id']), 'approve')
    work(owner_engine)
    done = get(member, run['id'])
    assert done['status'] == 'completed', (done['last_error_code'], done['events'][-4:])
    assert [method['release_id'] for method in done['auto_skills']] == [first['id']]
