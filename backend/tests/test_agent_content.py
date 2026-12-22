"""真实组织作用域内验证整包修订、版本隔离和受管来源。"""
import base64
import io
import json
from uuid import UUID
import zipfile

import pytest
from sqlalchemy.orm import Session

from app.models.catalog import ExpertRelease
from app.modules.workbuddy.runtime import role_policy
from tests.test_expert_releases import ok, preview
from tests.test_workbuddy_packages import bundle, import_package
from tests.test_workbuddy_runtime import team_archive

pytestmark = pytest.mark.current_experts
BASE = '/api/v1/admin/agents'


def imported(client, data):
    package = ok(import_package(client, data), 201)
    agent = next(a for a in package['agents'] if a['is_visible'])
    path = BASE + '/' + agent['id']
    row = ok(client.get(path))
    body = {'package_id': row['package_id'], 'definition': {'expected_version': row['version'], 'key': row['key']}}
    return path + '/content', row, body


def submit(client, path, body):
    review = ok(client.post(path + '/preview', json=body))
    return ok(client.patch(path, json={**body, 'expected_digest': review['digest']}))


def test_agent_long_text_icon_and_executor_validation(environment):
    admin = environment.client('one_admin')
    row = ok(admin.post(BASE, json={'name': '长指令', 'key': 'long-role', 'instructions': '文' * 60000,
                                   'executor_key': 'workbuddy', 'is_enabled': True, 'icon': 'book'}), 201)
    path = BASE + '/' + row['id']
    assert admin.patch(path, json={'expected_version': 1, 'executor_key': 'manuscript'}).status_code == 422
    assert admin.patch(path, json={'expected_version': 1, 'icon': '<img>'}).status_code == 422
    assert admin.patch(path, json={'expected_version': 1, 'instructions': '文' * 90000}).status_code == 422
    changed = ok(admin.patch(path, json={'expected_version': 1, 'instructions': 'a' * 200000}))
    assert changed['icon'] == 'book' and changed['instructions'] == 'a' * 200000
    assert admin.patch(path, json={'expected_version': 1, 'name': '过期修改'}).status_code == 409


def test_preserve_package_release_and_order(environment, owner_engine):
    admin = environment.client('one_admin')
    original = bundle()
    url, row, body = imported(admin, original)
    path, request = preview(admin, row)
    old = ok(admin.post(path, json=request), 201)
    public = ok(admin.post('/api/v1/admin/skills', json={'key': 'shared', 'name': '公共能力',
                'instructions': '公共说明', 'is_enabled': True}), 201)
    content = ok(admin.get(url))
    assert content['entry_path'] == 'agents/writer.md' and content['private_skills'][0]['id'] == row['skill_ids'][0]
    assert row['skills'][0]['is_private'] and not content['preload_enabled']
    manifest = json.loads(next(f['text'] for f in content['files'] if f['path'].endswith('plugin.json')))
    body['texts'] = {'skills/research/references/rules.md': '新版资料', 'skills/research/SKILL.md':
                     '---\nname: research\ndisplayName: 复核\n---\n新版方法',
                     'agents/writer.md': '---\nname: writer\nskills: [research]\n---',
                     '.codebuddy-plugin/plugin.json': json.dumps({**manifest, 'version': '2.0', 'tags': ['核对']})}
    body['definition'].update(name='修订后的专家', instructions='长' * 16000, icon='chart',
                              skill_ids=[public['id'], *row['skill_ids']], examples=['多行\n问题'])
    body['preload_enabled'] = True
    edited = submit(admin, url, body)
    assert edited['version'] == 2 and edited['id'] == row['id'] and edited['package_id'] != row['package_id']
    assert edited['published_release_id'] == old['release_id'] and edited['tags'] == ['核对']
    assert [s['name'] for s in edited['skills']] == ['公共能力', '复核']
    assert edited['skill_ids'][1] != row['skill_ids'][0]
    unlinked = admin.patch(BASE + '/' + edited['id'], json={'expected_version': 2, 'skill_ids': [public['id']]})
    assert unlinked.status_code == 422 and 'AGENT_PRELOAD_MISSING' in unlinked.text
    assert admin.get(f"/api/v1/admin/capability-packages/{row['package_id']}/archive").content == original
    assert admin.post(url + '/preview', json=body).status_code == 409
    assert ok(admin.get(path))['items'][0]['display_name'] == row['name']
    assert ok(admin.get(path + '?page=2'))['current_release']['release_id'] == old['release_id']
    path, request = preview(admin, edited)
    new = ok(admin.post(path, json=request), 201)
    with Session(owner_engine) as db:
        before, after = [db.get(ExpertRelease, UUID(r['release_id'])).snapshot for r in (old, new)]
        profile = after['profile']
        assert profile['instructions'] == '长' * 16000
        assert after['card']['icon'] == 'chart' and after['card']['examples'] == ['多行\n问题']
        assert profile['skills'][1]['instructions'] == '新版方法'
        assert profile['package']['preload_skills'] == ['research']
        assert profile['package']['role_preloads'] == {'writer': ['research']}
        assert '新版方法' in role_policy(profile) and '新版方法' not in role_policy(before['profile'])
        assert profile['package']['resources']['skills/research/references/rules.md'] == '新版资料'
        assert before['profile']['instructions'] == row['instructions']
        assert before['profile']['package']['resources']['skills/research/references/rules.md'] != '新版资料'


def test_package_isolation_and_review(environment):
    admin = environment.client('one_admin')
    url, row, body = imported(admin, bundle())
    body['texts'] = {'skills/research/references/rules.md': '修改前先预览'}
    for actor, status in [('one_member', 403), ('two_admin', 404)]:
        client = environment.client(actor)
        assert client.get(url).status_code == status
        assert client.post(url + '/preview', json=body).status_code == status
        assert client.patch(url, json={**body, 'expected_digest': 'a'*64}).status_code == status
    plan = ok(admin.post(url + '/preview', json=body))
    for path, text in [('../escape.md', '修改'), ('agents/writer.md', '正文'),
                       ('skills/research/SKILL.md', '---\nname: renamed\n---\n新内容'),
                       ('.codebuddy-plugin/plugin.json', '{"name":"bad","name":"duplicate"}')]:
        assert admin.post(url + '/preview', json={**body, 'texts': {path: text}}).status_code == 422
    body['definition']['name'] = '预览后篡改'
    assert admin.patch(url, json={**body, 'expected_digest': plan['digest']}).status_code == 409
    assert ok(admin.get(BASE + '/' + row['id'])) == row


def test_team_and_opaque_assets(environment):
    admin = environment.client('one_admin')
    data = io.BytesIO(team_archive())
    with zipfile.ZipFile(data, 'a') as archive:
        archive.writestr('assets/attachment.bin', b'before')
    url, original, body = imported(admin, data.getvalue())
    member = next(a for a in ok(admin.get(BASE))['items']
                  if a['package_id'] == original['package_id'] and a['source_name'] == 'reviewer')
    member_url = BASE + '/' + member['id'] + '/content'
    target = ok(admin.get(member_url))
    assert target['entry_agent']['id'] == original['id'] and target['member_path'] == 'agents/reviewer.md'
    assert admin.post(member_url + '/preview', json=body).status_code == 409
    body['texts'] = {'agents/reviewer.md': '---\nname: reviewer\nprofession: 专项复核\n---\n仔细验证'}
    body['assets'] = {'assets/attachment.bin': base64.b64encode(b'after').decode()}
    row = submit(admin, url, body)
    assert ok(admin.get(member_url))['entry_agent'] is None
    raw = admin.get(f"/api/v1/admin/capability-packages/{row['package_id']}/archive").content
    assert zipfile.ZipFile(io.BytesIO(raw)).read('assets/attachment.bin') == b'after'
    assert row['id'] == original['id']
    plan = ok(admin.post(BASE + '/' + row['id'] + '/releases/preview', json={'expected_version': row['version']}))
    assert plan['members'][0]['name'] == '专项复核'


def test_managed_source_is_copied_without_granting_permissions(environment):
    from tests.test_bundled_experts import preview as group_preview, publish
    admin = environment.client('one_admin')
    ok(publish(admin, 'core', group_preview(admin, 'core')))
    row = ok(admin.get(BASE))['items'][0]
    url = BASE + '/' + row['id'] + '/content'
    assert ok(admin.get(url))['copy_reason']
    body = {'package_id': row['package_id'], 'definition': {'expected_version': row['version'], 'name': '独立版本'}}
    assert admin.post(url + '/preview', json=body).status_code == 409
    copied = submit(admin, url, {**body, 'copy_key': 'copy-review'})
    assert copied['id'] != row['id'] and not copied['is_enabled'] and not copied['is_visible']
    assert not copied['published_release_id'] and copied['key'] == 'copy-review'
    assert ok(admin.get(BASE + '/' + row['id']))['version'] == row['version']


def test_preload_requires_link_and_review(environment):
    admin = environment.client('one_admin')
    url, _, body = imported(admin, bundle())
    body['texts'] = {'agents/writer.md': '---\nname: writer\nskills: [research]\n---'}
    review = ok(admin.post(url + '/preview', json=body))
    assert not review['preloads']
    body['preload_enabled'] = True
    assert admin.patch(url, json={**body, 'expected_digest': review['digest']}).status_code == 409
    body['definition']['skill_ids'] = []
    assert admin.post(url + '/preview', json=body).status_code == 422
    body['definition'].pop('skill_ids')
    body['texts']['skills/research/SKILL.md'] = '---\nname: research\n---\n' + '文' * 24001
    assert admin.post(url + '/preview', json=body).status_code == 422
    body['preload_enabled'] = False
    assert submit(admin, url, body)['version'] == 2


def test_image_replacement_and_original_attachments(environment):
    from PIL import Image

    admin = environment.client('one_admin')
    stream = io.BytesIO()
    Image.new('RGB', (64, 64), 'navy').save(stream, 'PNG')
    src = io.BytesIO()
    with zipfile.ZipFile(src, 'w') as archive:
        archive.writestr('wrap/.codebuddy-plugin/plugin.json', json.dumps(
            {'name': 'avatar-test', 'avatar': 'assets/icon.png', 'agentName': 'writer'}))
        archive.writestr('wrap/agents/writer.md', '原角色')
        archive.writestr('wrap/assets/icon.png', stream.getvalue())
        archive.writestr('wrap/assets/raw.bin', b'original')
        archive.writestr('wrap/.env.example', b'')
    url, _, body = imported(admin, src.getvalue())
    review = ok(admin.get(url))
    assert review['avatar'] and '.env.example' not in {f['path'] for f in review['files']}
    assert admin.post(url + '/preview', json={**body, 'assets': {'.env.example': ''}}).status_code == 422
    assert admin.post(url + '/preview', json={**body, 'assets': {'assets/icon.png': 'YWJj'}}).status_code == 422
    new = io.BytesIO()
    Image.new('RGB', (48, 48), 'red').save(new, 'PNG')
    updated = submit(admin, url, {**body, 'assets': {'assets/icon.png': base64.b64encode(new.getvalue()).decode()}})
    assert ok(admin.get(url))['avatar'] != review['avatar']
    raw = admin.get(f"/api/v1/admin/capability-packages/{updated['package_id']}/archive").content
    assert zipfile.ZipFile(io.BytesIO(raw)).read('assets/raw.bin') == b'original'
