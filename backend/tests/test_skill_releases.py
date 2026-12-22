"""Independent skill releases across the real catalog, Ask and admin APIs."""
import io
import zipfile
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.models.catalog import ExpertRelease
from tests.test_chat_runs import ask, configured, events
from tests.test_chat_skills import bind, provider
from tests.test_definition_catalog import definitions, patch
from tests.test_expert_releases import new_agent, ok, preview as preview_expert


def release_path(skill):
    return f'/api/v1/admin/skills/{skill["id"]}/releases'


def publish(admin, skill):
    path = release_path(skill)
    preview = ok(admin.post(path + '/preview', json={'expected_version': skill['version']}))
    request = {key: preview[key] for key in ('expected_version', 'expected_active_release_id', 'expected_digest')}
    request['client_request_id'] = str(uuid4())
    row = ok(admin.post(path, json=request), 201)
    assert ok(admin.post(path, json=request), 201)['id'] == row['id']
    return row


def select(skill, version):
    return {'kind': 'skill', 'definition_id': skill['id'], 'key': skill['key'],
            'version': version['definition_revision'], 'release_id': version['id']}


def test_outline_publish_select_rollback_revoke(environment, owner_engine, monkeypatch):
    admin, member, model, legacy = configured(environment, 'api')
    skill = next(row for row in definitions(admin, 'skills') if row['key'] == 'manuscript-plan')
    original = skill['instructions']
    bind(member, legacy, skill)
    assert ok(member.get(f'/api/v1/conversations/{legacy}'))['skill_release_id'] is None
    expert = new_agent(admin, skill_ids=[skill['id']])
    expert_path, request = preview_expert(admin, expert)
    expert_release = ok(admin.post(expert_path, json=request), 201)
    expert_chat = ok(member.post('/api/v1/conversations', json={'title': '专家会话', 'agent_key': expert['key'],
        'expected_expert_release_id': expert_release['release_id'], 'model_config_id': model['id']}), 201)
    one = publish(admin, skill)
    path = release_path(skill)
    assert member.get(path).status_code == 403
    assert environment.client('two_admin').get(path).status_code == 404
    new = ok(member.post('/api/v1/conversations', json={'title': '精确绑定',
        'skill_id': skill['id'], 'skill_release_id': one['id'], 'skill_version': skill['version']}), 201)['id']
    calls = []
    provider(monkeypatch, calls, 'api')
    legacy_answer = events(ask(member, legacy, '按旧会话设置规划'))[-1]['message']
    assert legacy_answer['run']['skill']['release_id'] == one['id']

    revised = patch(admin, 'skills', skill, instructions=original + '\n\n第二版验收标记：先核对证据编号。')
    active = ok(member.get(f'/api/v1/skills/{skill["id"]}'))
    assert active['release_id'] == one['id'] and 'instructions' not in active
    two = publish(admin, revised)
    choices = ok(member.get('/api/v1/conversations/options'))['skills']
    public = ok(member.get('/api/v1/skills/catalog', params={'q': skill['key']}))['items']
    assert public == [row for row in choices if row['id'] == skill['id']]
    assert public[0]['release_id'] == two['id'] and 'instructions' not in public[0]

    first = events(ask(member, new, '固定第一版'))[-1]['message']
    assert first['run']['skill']['release_id'] == one['id']
    assert '第二版验收标记' not in calls[-1]['messages'][0]['content']
    stale = ask(member, new, '旧版不可用于新单轮选择', selection=select(skill, one))
    assert stale.status_code == 409 and stale.json()['error']['code'] == 'SKILL_VERSION_CHANGED'
    second = events(ask(member, new, '单轮选择第二版', selection=select(skill, two)))[-1]['message']
    assert second['run']['skill']['release_id'] == two['id']
    assert '第二版验收标记' in calls[-1]['messages'][0]['content']
    assert ok(member.get(f'/api/v1/conversations/{new}'))['selected_skill']['release_id'] == one['id']

    ok(admin.post(f'{path}/{one["id"]}/activate', json={'expected_active_release_id': two['id']}))
    assert ok(member.get(f'/api/v1/skills/{skill["id"]}'))['release_id'] == one['id']
    retried = events(ask(member, new, '', user_message_id=second['reply_to_id'],
        retry_from_assistant_message_id=second['id']))[-1]['message']
    assert retried['run']['skill']['release_id'] == two['id']
    assert '第二版验收标记' in calls[-1]['messages'][0]['content']
    ok(admin.post(f'{path}/{two["id"]}/revoke', json={'reason': '撤回第二版', 'expected_active_release_id': one['id']}))
    denied = ask(member, new, '', user_message_id=second['reply_to_id'], retry_from_assistant_message_id=second['id'])
    assert denied.status_code == 409 and denied.json()['error']['code'] == 'SKILL_RELEASE_REVOKED'
    ok(admin.post(f'{path}/{one["id"]}/revoke', json={'reason': '撤回第一版', 'expected_active_release_id': one['id']}))
    assert member.get(f'/api/v1/skills/{skill["id"]}').status_code == 404
    assert not ok(member.get(f'/api/v1/conversations/{new}'))['selected_skill']['chat_available']
    assert ask(member, new).json()['error']['code'] == 'SKILL_RELEASE_REVOKED'
    assert ask(member, legacy).json()['error']['code'] == 'SKILL_RELEASE_UNAVAILABLE'
    history = ok(member.get(f'/api/v1/conversations/{new}/messages'))['items']
    assert any(row.get('run', {}).get('skill', {}).get('release_id') == two['id'] for row in history)
    assert ok(member.get(f'/api/v1/conversations/{expert_chat["id"]}'))['expert_release_id'] == expert_release['release_id']
    assert ok(member.get(f'/api/v1/agents/catalog/{expert["key"]}'))['release_id'] == expert_release['release_id']
    with Session(owner_engine) as db:
        saved = db.get(ExpertRelease, UUID(expert_release['release_id'])).snapshot
        assert saved['profile']['skills'][0]['instructions'].startswith(original)


def test_standalone_package_revision_keeps_skill_id_and_active_release(environment):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    path = '/api/v1/admin/capability-packages'

    def import_version(version, body, **target):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('SKILL.md', f'---\nname: outline-package\nversion: "{version}"\n---\n{body}')
        file = {'file': ('skill.zip', buffer.getvalue(), 'application/zip')}
        preview = ok(admin.post(path + '/preview', files=file, data=target))
        data = {**target, 'expected_sha256': preview['package']['sha256'], **({} if target else {'skill_draft': 'true'})}
        return ok(admin.post(path, files=file, data=data), 201)

    first = import_version('1.0.0', '第一版包规程。')
    ident = first['skills'][0]['id']
    skill = ok(admin.get(f'/api/v1/admin/skills/{ident}'))
    assert skill['uses_releases'] and member.get(f'/api/v1/skills/{ident}').status_code == 404
    one = publish(admin, skill)
    second = import_version('2.0.0', '第二版包规程。', target_skill_id=ident, expected_version=skill['version'])
    assert second['target_skill_id'] == second['skills'][0]['id'] == ident
    assert ok(member.get(f'/api/v1/skills/{ident}'))['source_version'] == '1.0.0'
    two = publish(admin, ok(admin.get(f'/api/v1/admin/skills/{ident}')))
    assert one['id'] != two['id'] and ok(member.get(f'/api/v1/skills/{ident}'))['source_version'] == '2.0.0'
    assert ok(admin.get(release_path(skill) + '/' + one['id']))['instructions'] == '第一版包规程。'
