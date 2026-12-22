"""Cross-source listing and sandbox-free archive import through the actual market routes."""
import io
import json
import zipfile
from hashlib import sha256

import httpx
import pytest
from fastapi import HTTPException

from app.integrations import skillhub
from tests.test_definition_catalog import patch
from tests.test_expert_releases import ok
from tests.test_skill_releases import publish

MARKET = '/api/v1/skills/market'
LIBRARY = '/api/v1/capability-library'


def test_suite_state_and_addition_counts_are_scoped(environment):
    member, admin = environment.client('one_member'), environment.client('one_admin')
    other = environment.client('two_member')
    suite = ok(member.get(f'{MARKET}/suites'))['items'][0]
    assert suite['id'] == 'builtin-manuscript' and len(suite['skills']) == 3
    suite_url = f'{MARKET}/suites/{suite["id"]}'
    skill_id = suite['skills'][0]['id']
    for _ in range(2):
        ok(member.post(f'{LIBRARY}/skills/{skill_id}'))
        assert ok(member.post(suite_url))['enabled']
    cards = ok(admin.get(f'{MARKET}/recommended'))['items']
    card = next(item for item in cards if item['id'] == skill_id)
    assert card['featured'] and card['install_count'] == 1 and card['use_count'] == 0
    assert 'instructions' not in card
    assert all(item['install_count'] == 0 for item in ok(other.get(f'{MARKET}/recommended'))['items'])
    assert not ok(admin.get(f'{MARKET}/suites'))['items'][0]['installed']
    assert other.put(suite_url, json={'enabled': False}).status_code == 404
    assert not ok(member.put(suite_url, json={'enabled': False}))['enabled']
    assert not ok(member.post(suite_url))['enabled']  # an add retry does not resume a disabled suite
    assert ok(member.put(suite_url, json={'enabled': True}))['enabled']
    assert member.delete(suite_url).status_code == 204
    assert [item['definition_id'] for item in ok(member.get(LIBRARY))['items']] == [skill_id]


def make_zip(version: str, runtime: str = '') -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('SKILL.md', f'---\nname: hub-review\nversion: "{version}"\n{runtime}---\n核对证据版本 {version}。')
    return output.getvalue()


def test_organization_suite_appears_after_both_skills_are_published(environment):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('.codebuddy-plugin/plugin.json', json.dumps({'name': 'review-suite', 'version': '1.0.0'}))
        for key in ('evidence-review', 'text-review'):
            archive.writestr(f'skills/{key}/SKILL.md', f'---\nname: {key}\n---\n核对引用与待核实结论。')
    data = output.getvalue()
    imported = ok(admin.post('/api/v1/admin/capability-packages',
        files={'file': ('suite.zip', data, 'application/zip')},
        data={'expected_sha256': sha256(data).hexdigest(), 'skill_draft': 'true'}), 201)
    suite_id = 'package-' + imported['package']['id']
    assert all(item['id'] != suite_id for item in ok(member.get(f'{MARKET}/suites'))['items'])
    skill_ids = [item['id'] for item in imported['skills']]
    for skill_id in skill_ids:
        publish(admin, ok(admin.get(f'/api/v1/admin/skills/{skill_id}')))
    suite = next(item for item in ok(member.get(f'{MARKET}/suites'))['items'] if item['id'] == suite_id)
    assert {item['id'] for item in suite['skills']} == set(skill_ids)
    assert ok(member.post(f'{MARKET}/suites/{suite_id}'))['enabled']
    assert environment.client('two_member').post(f'{MARKET}/suites/{suite_id}').status_code == 404

    path = f'/api/v1/admin/skills/{skill_ids[0]}'
    definition = ok(admin.get(path))
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('.codebuddy-plugin/plugin.json', json.dumps({'name': 'review-suite', 'version': '2.0.0'}))
        archive.writestr('skills/revised/SKILL.md', f'---\nname: {definition["source_name"]}\n---\n修订审校流程。')
    revised = output.getvalue()
    ok(admin.post('/api/v1/admin/capability-packages',
        files={'file': ('revision.zip', revised, 'application/zip')},
        data={'expected_sha256': sha256(revised).hexdigest(), 'target_skill_id': definition['id'],
              'expected_version': definition['version']}), 201)
    publish(admin, ok(admin.get(path)))
    saved = next(item for item in ok(member.get(f'{MARKET}/suites'))['items'] if item['id'] == suite_id)
    assert saved['enabled'] and {item['id'] for item in saved['skills']} == set(skill_ids)


def test_download_rejects_untrusted_redirect_without_following(monkeypatch):
    client = httpx.Client
    visited = []

    def respond(request):
        visited.append(request.url.host)
        return httpx.Response(302, headers={'Location': 'https://example.test/file.zip'})

    monkeypatch.setattr(skillhub.httpx, 'Client', lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    with pytest.raises(HTTPException) as exc:
        skillhub.download('hub-review', '1.0.0')
    assert exc.value.detail['code'] == 'SKILLHUB_DOWNLOAD_HOST'
    assert visited == ['api.skillhub.cn']


def test_skillhub_import_pins_bytes_and_uses_existing_releases(environment, monkeypatch):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    versions = {version: make_zip(version) for version in ('1.0.0', '2.0.0')}
    calls = []

    def download(slug, version):
        calls.append((slug, version))
        return versions[version]

    monkeypatch.setattr(skillhub, 'download', download)
    monkeypatch.setattr(skillhub, 'detail', lambda slug: {'slug': slug, 'version': '2.0.0'})
    path = f'{MARKET}/skillhub/hub-review'
    assert member.post(path + '/preview', json={'version': '1.0.0'}).status_code == 403
    assert not calls
    first = ok(admin.post(path + '/preview', json={'version': '1.0.0'}))
    digest = first['package']['sha256']
    assert digest == sha256(versions['1.0.0']).hexdigest()
    assert admin.post(path + '/import', json={'version': '1.0.0', 'expected_sha256': '0' * 64}).status_code == 409
    request = {'version': '1.0.0', 'expected_sha256': digest}
    imported = ok(admin.post(path + '/import', json=request), 201)
    ident = imported['skills'][0]['id']
    assert imported['local']['status'] == 'draft' and imported['local']['published_version'] is None
    assert ok(admin.get(path))['local']['skill_id'] == ident
    assert ok(member.get(path))['local'] is None
    assert ok(admin.post(path + '/import', json=request), 201)['reused']
    assert member.get(f'/api/v1/skills/{ident}').status_code == 404
    url = f'/api/v1/admin/skills/{ident}'
    definition = ok(admin.get(url))
    assert definition['uses_releases'] and not definition['is_enabled']
    release = publish(admin, definition)
    patch(admin, 'skills', ok(admin.get(url)), is_enabled=True)
    assert ok(member.get(f'/api/v1/skills/{ident}'))['release_id'] == release['id']
    assert ok(member.get(path))['local']['status'] == 'available'
    assert not ok(member.get(path))['local']['added']

    second = ok(admin.post(path + '/preview', json={'version': '2.0.0'}))
    target = second['update_target']
    assert target['id'] == ident
    revised = ok(admin.post(path + '/import', json={'version': '2.0.0', 'expected_sha256': second['package']['sha256'],
        'target_skill_id': target['id'], 'expected_version': target['expected_version']}), 201)
    assert revised['target_skill_id'] == ident
    assert revised['local']['has_draft_update'] and revised['local']['published_version'] == '1.0.0'
    assert ok(member.get(f'/api/v1/skills/{ident}'))['release_id'] == release['id']
    publish(admin, ok(admin.get(url)))
    assert ok(member.get(f'/api/v1/skills/{ident}'))['source_version'] == '2.0.0'
    assert ok(member.get(path))['local']['published_version'] == '2.0.0'


def test_skillhub_install_reuses_release_and_projects_member_state(environment, monkeypatch):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    outsider = environment.client('two_admin')
    archive = make_zip('1.0.0')
    item = {'slug': 'hub-review', 'version': '1.0.0'}
    monkeypatch.setattr(skillhub, 'download', lambda *_: archive)
    monkeypatch.setattr(skillhub, 'detail', lambda _: item)
    monkeypatch.setattr(skillhub, 'listing', lambda *_: {'items': [item], 'total': 1})
    listing = f'{MARKET}/skillhub'
    path = listing + '/hub-review'
    preview = ok(admin.post(path + '/preview', json={'version': item['version']}))
    assert preview['installation_blocker'] is None
    body = {'version': item['version'], 'expected_sha256': preview['package']['sha256'], 'install': True}
    assert member.post(path + '/import', json=body).status_code == 403
    installed = ok(admin.post(path + '/import', json=body), 201)
    state = installed['local']
    ident = state['skill_id']
    assert state['status'] == 'available' and state['added'] and state['release_no'] == 1
    retry = ok(admin.post(path + '/import', json=body), 201)
    assert retry['reused'] and retry['local'] == state
    assert len(ok(admin.get(f'/api/v1/admin/skills/{ident}/releases'))['items']) == 1
    assert ok(admin.get(listing))['items'][0]['local'] == state
    assert not ok(member.get(path))['local']['added']
    assert ok(outsider.get(path))['local'] is None
    assert 'local' not in item
    assert ok(member.get(f'/api/v1/skills/{ident}'))['chat_available']
    patch(admin, 'skills', ok(admin.get(f'/api/v1/admin/skills/{ident}')), is_enabled=False)
    assert ok(admin.get(path))['local']['status'] == 'disabled'
    assert ok(admin.get(path))['local']['added']


def test_skillhub_tool_source_requires_draft_and_failed_install_rolls_back(environment, monkeypatch):
    admin = environment.client('one_admin')
    archive = make_zip('1.0.0', 'tools: [read, exec]\n')
    path = f'{MARKET}/skillhub/hub-review'
    monkeypatch.setattr(skillhub, 'download', lambda *_: archive)
    monkeypatch.setattr(skillhub, 'detail', lambda slug: {'slug': slug, 'version': '1.0.0'})
    preview = ok(admin.post(path + '/preview', json={'version': '1.0.0'}))
    assert preview['installation_blocker']
    body = {'version': '1.0.0', 'expected_sha256': preview['package']['sha256']}
    assert admin.post(path + '/import', json=body | {'install': True}).status_code == 422
    assert ok(admin.get(path))['local'] is None
    result = ok(admin.post(path + '/import', json=body), 201)
    assert result['local']['blocker'] and result['local']['status'] == 'draft' and not result['local']['added']
