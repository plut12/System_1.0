"""在临时目录与夹具组织中验证专家、专家团和技能的预览及增量发布。"""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.models.catalog import ExpertRelease

pytestmark = pytest.mark.current_experts

API = '/api/v1/admin/catalog-folders'


@pytest.fixture
def folder(environment, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), 'catalog_folders_root', str(tmp_path))
    return tmp_path / str(environment.accounts['one_admin'].org_id)


def write(root, relative, content):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return path


def skill(root, body='逐项核对资料。'):
    return write(root, 'skills/check-source/SKILL.md',
                 f'---\nname: 资料核对\ndescription: 检查来源\n---\n{body}\n')


def group(root):
    skill(root)
    write(root, 'experts/reviewer/EXPERT.md',
          '---\nname: 复核员\ndescription: 复核数据\nskills: [check-source]\n---\n核查引用和计算。\n')
    write(root, 'experts/editor/EXPERT.md',
          '---\nname: 编辑\ndescription: 检查表述\nskills: []\n---\n核查术语。\n')
    write(root, 'teams/review-team/team.json', json.dumps({
        'name': '审校组', 'instructions': '综合成员意见。', 'members': ['reviewer', 'editor'],
        'execution': 'parallel',
    }, ensure_ascii=False))


def data(response):
    assert response.is_success, response.status_code
    return response.json()


def preview(admin):
    return data(admin.get(API + '/preview'))


def publish(admin, plan):
    return admin.post(API + '/publish', json={'expected_digest': plan['digest']})


def actions(plan):
    return {item['key']: item['action'] for item in plan['items']}


def definitions(admin, kind):
    return {item['key']: item for item in data(admin.get('/api/v1/admin/' + kind))['items']}


def assert_conflict(admin, *keys):
    plan = preview(admin)
    assert not plan['can_publish']
    items = {item['key']: item for item in plan['items']}
    for key in keys:
        assert items[key]['action'] == 'conflict' and items[key]['reason']
    assert publish(admin, plan).status_code == 409
    return plan


def test_preview_is_read_only_and_publish_refreshes_only_dependents(environment, folder):
    group(folder)
    admin, member = environment.client('one_admin'), environment.client('one_member')
    first = preview(admin)
    assert first['can_publish'] and preview(admin)['digest'] == first['digest']
    assert {(row['kind'], row['key'], row['action']) for row in first['items']} == {
        ('skill', 'check-source', 'create'), ('expert', 'reviewer', 'create'),
        ('expert', 'editor', 'create'), ('team', 'review-team', 'create')}
    assert not definitions(admin, 'agents')
    assert 'check-source' not in definitions(admin, 'skills')
    assert data(publish(admin, first))['published'] == 4
    assert publish(admin, first).status_code == 409
    old = definitions(admin, 'agents')
    original = definitions(admin, 'skills')['check-source']
    assert old['reviewer']['skill_ids'] == [original['id']]
    card = data(member.get('/api/v1/agents/catalog/review-team'))
    assert card['expert_type'] == 'team' and card['team_execution'] == 'parallel'
    assert [row['key'] for row in card['members']] == ['reviewer', 'editor']

    clean = preview(admin)
    assert set(actions(clean).values()) == {'unchanged'}
    assert data(publish(admin, clean))['published'] == 0
    skill(folder, '先核对日期，再核对原文。')
    revised = preview(admin)
    assert actions(revised) == {'check-source': 'update', 'reviewer': 'update',
                                'editor': 'unchanged', 'review-team': 'update'}
    diff = next(row for row in revised['items'] if row['kind'] == 'skill')
    assert diff['previous_instructions'] == '逐项核对资料。'
    assert diff['instructions'] == '先核对日期，再核对原文。'
    assert data(publish(admin, revised))['published'] == 3
    new = definitions(admin, 'agents')
    current = definitions(admin, 'skills')['check-source']
    assert original['id'] == current['id'] and original['active_release_id'] != current['active_release_id']
    assert new['editor']['published_release_id'] == old['editor']['published_release_id']
    for key in ('reviewer', 'review-team'):
        assert new[key]['id'] == old[key]['id']
        assert new[key]['published_release_id'] != old[key]['published_release_id']
    actor = environment.accounts['one_admin']
    with SessionFactory() as db:
        set_memory_scope(db, actor.org_id, actor.member_id)
        for agents, method in [(old, original), (new, current)]:
            expert = db.get(ExpertRelease, UUID(agents['reviewer']['published_release_id']))
            saved = expert.snapshot['profile']['skills'][0]
            assert saved['release_id'] == method['active_release_id']
            assert saved['instructions'] == method['instructions']
            team = db.get(ExpertRelease, UUID(agents['review-team']['published_release_id']))
            assert team.snapshot['member_release_ids'] == [
                agents[key]['published_release_id'] for key in ('reviewer', 'editor')]
    assert set(actions(preview(admin)).values()) == {'unchanged'}


def test_organization_scope_member_denial_and_stale_preview(environment, folder):
    skill(folder)
    other_root = folder.parent / str(environment.accounts['two_admin'].org_id)
    skill(other_root, '仅供第二组织使用。')
    admin, other = environment.client('one_admin'), environment.client('two_admin')
    member = environment.client('one_member')
    first = preview(admin)
    assert member.get(API + '/preview').status_code == 403
    assert publish(member, first).status_code == 403
    assert publish(other, first).status_code == 409
    skill(folder, '预览后改动。')
    assert publish(admin, first).status_code == 409
    assert 'check-source' not in definitions(admin, 'skills')
    assert data(publish(admin, preview(admin)))['published'] == 1
    assert 'check-source' not in definitions(other, 'skills')
    assert data(publish(other, preview(other)))['published'] == 1
    assert definitions(admin, 'skills')['check-source']['instructions'] == '预览后改动。'
    assert definitions(other, 'skills')['check-source']['instructions'] == '仅供第二组织使用。'


def test_foreign_source_and_unresolved_dependencies_block_whole_batch(environment, folder):
    admin = environment.client('one_admin')
    original = data(admin.post('/api/v1/admin/skills', json={
        'key': 'check-source', 'name': '手工定义', 'is_enabled': True, 'instructions': '请保留。'}))
    group(folder)
    assert_conflict(admin, 'check-source')
    assert definitions(admin, 'skills')['check-source']['id'] == original['id']
    assert not definitions(admin, 'agents')
    # 同名手工定义无法满足目录专家的依赖。
    (folder / 'skills' / 'check-source').rename(folder.parent / 'outside-skills')
    (folder / 'experts' / 'editor').rename(folder.parent / 'outside-experts')
    assert_conflict(admin, 'reviewer', 'review-team')
    assert not definitions(admin, 'agents')


def test_missing_source_retains_releases_and_blocks_dependent(environment, folder):
    group(folder)
    admin = environment.client('one_admin')
    assert data(publish(admin, preview(admin)))['published'] == 4
    original = definitions(admin, 'skills')['check-source']
    (folder / 'skills' / 'check-source').rename(folder.parent / 'moved-skill')
    plan = assert_conflict(admin, 'reviewer')
    assert actions(plan)['check-source'] == 'missing'
    saved = definitions(admin, 'skills')['check-source']
    assert saved['active_release_id'] == original['active_release_id'] and saved['is_enabled']


def test_manual_edit_cannot_be_overwritten_by_folder(environment, folder):
    admin = environment.client('one_admin')
    skill(folder)
    assert data(publish(admin, preview(admin)))['published'] == 1
    row = definitions(admin, 'skills')['check-source']
    skill(folder, '本地新稿。')
    pending = preview(admin)
    data(admin.patch(f'/api/v1/admin/skills/{row["id"]}', json={
        'expected_version': row['version'], 'instructions': '后台人工修订。'}))
    assert publish(admin, pending).status_code == 409
    assert_conflict(admin, 'check-source')
    assert definitions(admin, 'skills')['check-source']['instructions'] == '后台人工修订。'


def test_manual_rollback_is_preserved_even_when_source_is_unchanged(environment, folder):
    admin = environment.client('one_admin')
    skill(folder)
    assert data(publish(admin, preview(admin)))['published'] == 1
    first = definitions(admin, 'skills')['check-source']
    skill(folder, '第二版。')
    assert data(publish(admin, preview(admin)))['published'] == 1
    second = definitions(admin, 'skills')['check-source']
    url = f'/api/v1/admin/skills/{first["id"]}/releases/{first["active_release_id"]}/activate'
    data(admin.post(url, json={'expected_active_release_id': second['active_release_id']}))
    assert_conflict(admin, 'check-source')
    assert definitions(admin, 'skills')['check-source']['active_release_id'] == first['active_release_id']


def test_malformed_definition_fails_both_preview_and_publish(environment, folder):
    admin = environment.client('one_admin')
    skill(folder)
    pending = preview(admin)
    write(folder, 'teams/broken/team.json', '{"members": [')
    assert admin.get(API + '/preview').status_code == 422
    assert publish(admin, pending).status_code == 422
    assert 'check-source' not in definitions(admin, 'skills')


def test_late_failure_rolls_back_dependency_releases(environment, folder):
    group(folder)
    admin = environment.client('one_admin')
    plan = preview(admin)

    def interrupt_team(session, flush_context, instances):
        for row in session.new:
            if (isinstance(row, ExpertRelease) and row.org_id == environment.accounts['one_admin'].org_id
                    and row.snapshot['card']['expert_type'] == 'team'):
                fail(409, 'TEST_TEAM_CONFLICT', '测试事务回滚')

    event.listen(Session, 'before_flush', interrupt_team)
    try:
        failed = publish(admin, plan)
        assert failed.status_code == 409 and failed.json()['error']['code'] == 'TEST_TEAM_CONFLICT'
    finally:
        event.remove(Session, 'before_flush', interrupt_team)
    assert not definitions(admin, 'agents')
    assert 'check-source' not in definitions(admin, 'skills')
    assert data(publish(admin, plan))['published'] == 4


def test_concurrent_publish_applies_the_same_preview_once(environment, folder):
    skill(folder)
    admins = [environment.client('one_admin') for _ in range(2)]
    plan = preview(admins[0])
    barrier = Barrier(2, timeout=10)

    def submit(admin):
        barrier.wait()
        return publish(admin, plan)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, admins))
    assert [response.status_code for response in responses if not response.is_success] == [409]
    assert [response.json()['published'] for response in responses if response.is_success] == [1]
    row = definitions(admins[0], 'skills')['check-source']
    versions = data(admins[0].get(f'/api/v1/admin/skills/{row["id"]}/releases'))['items']
    assert len(versions) == 1 and versions[0]['id'] == row['active_release_id']


def test_edit_during_publish_rolls_back(environment, folder, monkeypatch):
    from app.services import catalog_folders

    admin = environment.client('one_admin')
    skill(folder)
    plan = preview(admin)
    original = catalog_folders.scan
    scans = []

    def changed(root, org):
        if scans:
            skill(folder, '审查完成后另存的新内容')
        scans.append(org)
        return original(root, org)

    monkeypatch.setattr(catalog_folders, 'scan', changed)
    assert publish(admin, plan).status_code == 409
    assert 'check-source' not in definitions(admin, 'skills')


def test_desktop_bind_publishes_from_container_path_only(environment, folder, monkeypatch):
    from pathlib import PureWindowsPath

    mounted = str(PureWindowsPath('E:/Haigong/catalog-folders') / folder.name)
    monkeypatch.setattr(get_settings(), 'catalog_folders_host_directory', mounted)
    admin, other = environment.client('one_admin'), environment.client('two_admin')
    assert admin.get(API + '/preview').status_code == 503
    assert other.get(API + '/preview').status_code == 403
    group(folder)
    plan = preview(admin)
    assert plan['directory'] == mounted and plan['can_publish']
    assert publish(other, plan).status_code == 403
    assert data(publish(admin, plan))['published'] == 4
    assert not preview(admin)['can_publish']
    assert admin.post(API + '/publish', json={'expected_digest': plan['digest'], 'directory': mounted}).status_code == 422


def test_planner_delegation_uses_release_not_admin_draft(environment, folder):
    from types import SimpleNamespace
    from app.modules.agents import loop_tools

    admin = environment.client('one_admin')
    write(folder, 'experts/proof-reader/EXPERT.md', '---\nname: 已发布\n---\n只使用确认版本。')
    data(publish(admin, preview(admin)))
    row = definitions(admin, 'agents')['proof-reader']
    data(admin.patch(f'/api/v1/admin/agents/{row["id"]}', json={
        'expected_version': row['version'], 'instructions': '未发布。', 'name': '未发布'}))
    actor = environment.accounts['one_member']
    permissions = {'agents:use', 'skills:use'}
    with SessionFactory() as db:
        set_memory_scope(db, actor.org_id, actor.member_id)
        _, agents, _ = loop_tools.available(db, actor.org_id, permissions)
        assert next(a for a in agents if a['key'] == row['key'])['name'] == '已发布'
        action = SimpleNamespace(action='delegate', name=row['key'], arguments={'task': '审校'})
        run = SimpleNamespace(request={}, org_id=actor.org_id)
        profile = loop_tools.validate_action(db, run, action, permissions)['_definition']
        assert profile['instructions'] == '只使用确认版本。'
        assert profile['expert_release']['release_id'] == row['published_release_id']


def test_folder_team_worker_keeps_selected_member_instructions(environment, folder, owner_engine, monkeypatch):
    from tests.test_autonomous_tasks import get, isolated_worker, reply, work
    from tests.test_chat_runs import configured, mocked
    from tests.test_expert_teams import start
    from app.modules.agents import loop_model

    admin, member, model, _ = configured(environment, 'api')
    group(folder)
    data(publish(admin, preview(admin)))

    def launch():
        card = data(member.get('/api/v1/agents/catalog/review-team'))
        return start(member, model, card, card)

    first = launch()
    skill(folder, '只对新发布生效。')
    data(publish(admin, preview(admin)))
    seen = []

    async def text_call(snapshot, instruction, task, context, **options):
        if task == '核查引用':
            seen.append(instruction)
        else:
            assert '资料核对' not in instruction
        return {'content': '已核对'}

    def respond(request):
        messages = json.loads(request.content)['messages']
        if '独立交付检查员' in messages[0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'}, 'api')
        context = json.loads(messages[1]['content'])
        if not any(item.get('name') == 'delegate_team' for item in context['observations']):
            assert {agent['key'] for agent in context['available_agents']} == {'reviewer', 'editor'}
            assert {tool['name'] for tool in context['available_tools']} == {'delegate_team'}
            return reply({'action': 'tool', 'name': 'delegate_team', 'summary': '核对材料',
                          'arguments': {'jobs': [
                              {'id': 'verify', 'member_key': 'reviewer', 'task': '核查引用'},
                              {'id': 'edit', 'member_key': 'editor', 'task': '核查表述'}]}}, 'api')
        if context['tasks'][0]['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '已汇总',
                          'tasks': [{**context['tasks'][0], 'status': 'completed'}]}, 'api')
        return reply({'action': 'reflect', 'summary': '检查',
                      'arguments': {'candidate': '两位成员已完成核对。'}}, 'api')

    monkeypatch.setattr(loop_model, 'text_call', text_call)
    mocked(monkeypatch, respond)
    isolated_worker(monkeypatch, environment)
    for task in (first, None):
        run = task or launch()
        work(owner_engine)
        result = get(member, run['id'])
        assert result['status'] == 'completed', result.get('last_error_code')
    assert len(seen) == 2
    assert '逐项核对资料。' in seen[0] and '只对新发布生效。' not in seen[0]
    assert '只对新发布生效。' in seen[1] and '逐项核对资料。' not in seen[1]
