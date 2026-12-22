"""GitHub OAuth, personal scope and the real planning worker, with offline providers."""

import json
import secrets
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from app.integrations import github, work_apps
from app.models.integrations import IntegrationAccount, IntegrationOperation
from app.models.tasks import TaskRun
from app.services.integration_access import now
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.test_autonomous_tasks import (
    PLAN,
    get,
    isolated_worker,
    reply,
    respond,
    setup,
    work,
)
from tests.test_chat_runs import mocked
from tests.test_expert_releases import new_agent, ok, preview
from tests.test_integration_api import BASE, configure, lookup

REPO = {'id': '391', 'name': 'sample/project'}
PR = {
    'number': 8,
    'title': 'Fix loading',
    'author': 'contributor',
    'updated_at': '2026-12-12T06:20:00Z',
    'url': 'https://github.com/sample/project/pull/8',
}


@pytest.fixture()
def provider(monkeypatch):
    monkeypatch.setenv('HAIGONG_GITHUB_CLIENT_ID', secrets.token_hex(10))
    monkeypatch.setenv('HAIGONG_GITHUB_CLIENT_SECRET', secrets.token_urlsafe(44))
    monkeypatch.setenv('HAIGONG_GITHUB_REDIRECT_URI', 'https://app.example.org/integrations/callback')
    calls = []
    identity = {
        'credential': secrets.token_urlsafe(35),
        'refresh_token': secrets.token_urlsafe(40),
        'expires_in': 3600,
        'subject': '123',
        'account_label': 'test-user',
    }

    def exchange(*_):
        calls.append('exchange')
        return identity.copy()

    def verify(credential, resource):
        assert credential == identity['credential']
        calls.append(('verify', resource))
        if resource != REPO['id']:
            raise work_apps.AdapterError('denied')
        return REPO.copy()

    def pulls(credential, repo, *, page):
        assert repo == REPO and credential == identity['credential']
        calls.append(('list', page))
        return {'items': [PR], 'has_more': True}

    def summary(credential, repo, *, number):
        assert repo == REPO and credential == identity['credential']
        calls.append(('summary', number))
        return {**PR, 'additions': 52, 'deletions': 7, 'changed_files': 3}

    monkeypatch.setattr(github, 'exchange', exchange)
    monkeypatch.setattr(github, 'verify_repository', verify)
    monkeypatch.setattr(
        github,
        'resources',
        lambda credential, *, page: {'items': [REPO], 'has_more': page == 1},
    )
    monkeypatch.setattr(github, 'list_open_prs', pulls)
    monkeypatch.setattr(github, 'get_pr_summary', summary)
    return calls, identity


def attempt(member, rev):
    result = member.post(BASE + '/github/connect', json={'revision': rev})
    assert result.status_code == 200
    target = urlsplit(result.json()['url'])
    assert (target.scheme, target.netloc, target.path) == (
        'https',
        'github.com',
        '/login/oauth/authorize',
    )
    params = parse_qs(target.query)
    assert params['code_challenge_method'] == ['S256']
    return BASE + '/operations/' + result.json()['operation_id'], {
        'code': secrets.token_urlsafe(),
        'state': params['state'][0],
    }


def link(member, rev):
    path, code = attempt(member, rev)
    assert member.post(BASE + '/callback', json=code).status_code == 200
    assert member.get(path).json()['status'] == 'done'
    return lookup(member, 'github')['connection']['id']


def selection(binding):
    return {
        'content': '请列出最近更新的开放 PR，并说明变更规模',
        'client_request_id': str(uuid4()),
        'connector_selections': [
            {
                'service': 'github',
                'binding_id': binding,
                'resource_ids': [REPO['id']],
                'actions': ['list_open_prs', 'get_pr_summary'],
            }
        ],
    }


def test_catalog_no_services_and_private_scope(environment, monkeypatch):
    monkeypatch.setattr(work_apps, 'services', dict)
    member = environment.client('one_member')
    result = member.get(BASE + '/catalog')
    assert result.status_code == 200 and 'no-store' in result.headers['cache-control']
    data = result.json()
    assert not data['items'] and all(t['availability'] == 'pending' for t in data['templates'])
    assert {t['id'] for t in data['templates']} == {'github', 'feishu', 'remote-mcp'}
    assert 'templates' not in member.get(BASE).json()


def test_deployment_checks_are_redacted_and_admin_only(environment, monkeypatch, provider):
    admin = environment.client('one_admin')
    member = environment.client('one_member')
    marker = secrets.token_hex(16)
    monkeypatch.setenv('HAIGONG_WORK_APPS', marker)
    monkeypatch.setenv('HAIGONG_GITHUB_REDIRECT_URI', 'http://invalid.example.org/' + marker)
    result = admin.get(BASE + '/admin')
    assert result.status_code == 200 and 'no-store' in result.headers['cache-control']
    issues = result.json()['configuration_issues']
    assert marker not in result.text
    assert any('GitHub 配置格式无效' in issue for issue in issues)
    assert any('自定义服务清单无效' in issue for issue in issues)
    monkeypatch.delenv('HAIGONG_GITHUB_CLIENT_SECRET')
    assert 'GitHub 配置不完整' in admin.get(BASE + '/admin').text
    assert 'configuration_issues' not in member.get(BASE + '/catalog').json()
    assert member.get(BASE + '/admin').status_code == 403


def test_github_cancel_scope_refresh_and_disconnect(environment, provider, owner_engine, monkeypatch):
    admin, member, model, conv = setup(environment)
    calls, identity = provider
    rev = configure(admin, 'github', model_ids=[model['id']])
    other = environment.client('one_member')
    op, code = attempt(member, rev)
    assert other.get(op).status_code == 404
    assert other.post(op + '/cancel').status_code == 404
    assert member.post(op + '/cancel').json()['status'] == 'cancelled'
    assert member.post(BASE + '/callback', json=code).status_code == 409
    assert not calls
    binding = link(member, rev)
    assert (
        member.post(
            BASE + '/github/read',
            json={
                'connection_id': binding,
                'action': 'list_open_prs',
                'resource': 'foo',
            },
        ).status_code
        == 422
    )
    with Session(owner_engine) as db, db.begin():
        account = db.scalar(select(IntegrationAccount).where(IntegrationAccount.binding == UUID(binding)))
        assert (
            identity['credential'] not in account.ciphertext
            and identity['refresh_token'] not in account.ciphertext
        )
        account.expires_at = now() + timedelta(minutes=1)

    def refresh(service, key, subject):
        assert key == identity['refresh_token'] and subject == identity['subject']
        identity.update(
            credential=secrets.token_urlsafe(40),
            refresh_token=secrets.token_urlsafe(40),
        )
        calls.append('refresh')
        return identity.copy()

    monkeypatch.setattr(github, 'refresh', refresh)
    path = BASE + '/github/resources'
    args = {'connection_id': binding}
    assert admin.get(path, params=args).status_code == 409
    with monkeypatch.context() as patch:

        def timeout(*args, **kwargs):
            raise work_apps.AdapterError('unavailable')

        patch.setattr(github, 'resources', timeout)
        assert member.get(path, params=args).status_code == 502
    assert member.get(path, params=args).json() == {'items': [REPO], 'has_more': True}
    assert not member.get(path, params={**args, 'page': 2}).json()['has_more']
    assert calls == ['exchange', 'refresh']
    start = f'/api/v1/conversations/{conv}/task-runs'
    invalid = selection(binding)
    invalid['connector_selections'][0]['resource_ids'] = ['392']
    assert member.post(start, json=invalid).status_code == 403
    mixed = {**selection(binding), 'integration_source_id': str(uuid4())}
    assert member.post(start, json=mixed).status_code == 422
    valid = selection(binding)
    assert member.post(start, json=valid).status_code == 201
    valid['connector_selections'][0]['actions'] = ['list_open_prs']
    assert member.post(start, json=valid).status_code == 409
    assert member.post(BASE + '/github/disconnect', json=args).status_code == 200
    assert member.get(path, params=args).status_code == 409


@pytest.mark.parametrize('expert, closed', [(False, False), (True, False), (False, True)])
def test_live_pr_worker_and_revocation(environment, provider, owner_engine, monkeypatch, expert, closed):
    admin, member, model, conv = setup(environment)
    calls, identity = provider
    rev = configure(admin, 'github', model_ids=[model['id']])
    binding = link(member, rev)
    body = selection(binding)
    if expert:
        agent = new_agent(admin)
        path, _ = preview(admin, agent)
        opts = ok(admin.post(path + '/preview', json={'expected_version': agent['version']}))
        keys = [v['key'] for v in opts['tool_options'] if v['key'].startswith('external_')]
        assert len(keys) == 2
        for scope in (keys[:1], keys):
            path, payload = preview(admin, agent, scope)
            release = ok(admin.post(path, json=payload), 201)
            body['expected_expert_release_id'] = release['release_id']
            conv = ok(
                member.post(
                    '/api/v1/conversations',
                    json={
                        'agent_key': agent['key'],
                        'model_config_id': model['id'],
                        'expected_expert_release_id': release['release_id'],
                        'client_request_id': str(uuid4()),
                    },
                ),
                201,
            )['id']
            if len(scope) == 1:
                denied = member.post(f'/api/v1/conversations/{conv}/task-runs', json=body)
                assert denied.status_code == 409 and denied.json()['error']['code'] == 'INTEGRATION_EXPERT'
    isolated_worker(monkeypatch, environment)
    answer = '开放 PR #8 修改了 3 个文件，增加 52 行、删除 7 行。' + PR['url']
    if closed:

        def closed_summary(credential, repo, *, number):
            calls.append(('summary', number))
            raise work_apps.AdapterError('closed')

        monkeypatch.setattr(github, 'get_pr_summary', closed_summary)
        answer = '列表中的 PR #8 随后已关闭，未获取变更规模。' + PR['url']
    contexts = []

    def decide(request):
        data = json.loads(request.content)
        context = json.loads(data['messages'][1]['content'])
        contexts.append(context)
        if '独立交付检查员' in data['messages'][0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        if not context['tasks']:
            return reply({'action': 'plan', 'summary': '读取开放 PR', 'tasks': PLAN})
        if ('list', 1) not in calls:
            return reply(
                {
                    'action': 'tool',
                    'name': 'github_list_open_prs',
                    'summary': '读取列表',
                    'arguments': {'page': 1},
                }
            )
        if ('summary', 8) not in calls:
            return reply(
                {
                    'action': 'tool',
                    'name': 'github_get_pr_summary',
                    'summary': '读取变更',
                    'arguments': {'number': 8},
                }
            )
        if context['tasks'][0]['status'] != 'completed':
            return reply(
                {
                    'action': 'update_tasks',
                    'summary': '完成',
                    'tasks': [{**context['tasks'][0], 'status': 'completed'}],
                }
            )
        return reply({'action': 'reflect', 'summary': '检查', 'arguments': {'candidate': answer}})

    mocked(monkeypatch, decide)
    url = f'/api/v1/conversations/{conv}'
    start = url + '/task-runs'
    result = member.post(start, json=body)
    assert result.status_code == 201
    ident = result.json()['id']
    assert member.post(start, json=body).json()['id'] == ident
    work(owner_engine)
    run = get(member, ident)
    if run['status'] == 'waiting_plan':
        respond(member, run, 'approve')
        work(owner_engine)
        run = get(member, ident)
    assert (run['status'], run.get('last_error_code')) == ('completed', None)
    assert calls.count(('list', 1)) == calls.count(('summary', 8)) == 1
    assert calls.count(('verify', REPO['id'])) >= 3
    assert any('Fix loading' in str(context['observations']) for context in contexts)
    if closed:
        assert any('已关闭' in str(context['observations']) for context in contexts)
    for ctx in contexts:
        assert ctx['request']['connector']['repository'] == REPO['name']
        assert not ctx['request']['history'] and '_connector_grant' not in ctx['request']
        assert {tool['name'] for tool in ctx.get('available_tools', [])} <= {
            'github_list_open_prs',
            'github_get_pr_summary',
        }
        assert not ctx.get('available_agents') and not ctx.get('available_skills')
    with Session(owner_engine) as db:
        task = db.get(TaskRun, UUID(ident))
        grant = db.get(IntegrationOperation, UUID(task.request['_connector_grant']))
        assert grant.run_id == task.id and grant.binding == UUID(binding)
        for field in ('credential', 'refresh_token'):
            assert identity[field] not in str((contexts, task.request, task.state, run))
    message = member.get(url + '/messages').json()['items'][-1]
    assert answer in message['content'] and message['run']['integration']['mode'] == 'live'
    if expert:

        def removed(*args):
            raise work_apps.AdapterError('denied')

        monkeypatch.setattr(github, 'verify_repository', removed)
        retry = {**body, 'client_request_id': str(uuid4())}
        assert member.post(start, json=retry).status_code == 403
        assert lookup(member, 'github')['connection']['status'] == 'connected'
        assert member.get('/api/v1/task-runs/' + ident).status_code == 403
        assert answer not in member.get(url + '/messages').text
    elif closed:

        def expired(*args, **kwargs):
            raise work_apps.AdapterError('expired')

        monkeypatch.setattr(github, 'resources', expired)
        result = member.get(BASE + '/github/resources', params={'connection_id': binding})
        assert result.status_code == 409
        assert lookup(member, 'github')['connection']['status'] == 'expired'
        assert member.get('/api/v1/task-runs/' + ident).status_code == 403
    assert member.post(BASE + '/github/disconnect', json={'connection_id': binding}).status_code == 200
    assert member.get('/api/v1/task-runs/' + ident).status_code == 403
    assert answer not in member.get(url + '/messages').text


def test_only_approved_actions_and_revoked_queue(environment, provider, owner_engine, monkeypatch):
    admin, member, model, conv = setup(environment)
    rev = configure(admin, 'github', model_ids=[model['id']], approved_actions=['list_open_prs'])
    assert (
        len(
            next(t for t in member.get(BASE + '/catalog').json()['templates'] if t['id'] == 'github')[
                'examples'
            ]
        )
        == 1
    )
    body = selection(link(member, rev))
    start = f'/api/v1/conversations/{conv}/task-runs'
    assert member.post(start, json=body).status_code == 409
    body['connector_selections'][0]['actions'] = ['list_open_prs']
    ident = ok(member.post(start, json=body), 201)['id']
    configure(admin, 'github', enabled=False)
    calls = []
    mocked(monkeypatch, lambda request: calls.append(True))
    isolated_worker(monkeypatch, environment)
    work(owner_engine)
    assert not calls
    with Session(owner_engine) as db:
        task = db.get(TaskRun, UUID(ident))
        assert (task.status, task.last_error_code) == ('failed', 'INTEGRATION_REVOKED')
