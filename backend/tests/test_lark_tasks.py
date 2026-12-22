"""End-to-end planner integration. Do not contact any real organization, model or Feishu tenant."""

import json
import secrets
from uuid import uuid4

import httpx
import pytest

from app.integrations import (
    feishu,
    lark_catalog,
    lark_login,
    lark_runtime,
    lark_tools,
    work_apps,
)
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
from tests.test_expert_releases import ok
from tests.test_integration_api import BASE, configure, lookup


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setenv('HAIGONG_FEISHU_MODE', 'cli')
    for suffix in ('CLIENT_ID', 'CLIENT_SECRET', 'REDIRECT_URI'):
        monkeypatch.delenv('HAIGONG_FEISHU_' + suffix, raising=False)
    calls = []
    credential = 'lark_' + secrets.token_hex(16)
    identity = {
        'subject': work_apps._digest('ou_test'),
        'account_label': '演示成员',
        'granted_scopes': sorted({s for scopes in feishu.SCOPES.values() for s in scopes}),
    }

    def start(actions, previous=None):
        return {
            'profile': credential,
            'job': uuid4().hex,
            'stage': 'register',
            'interval': 0,
            'url': 'https://open.feishu.cn/page/cli?user_code=demo',
        }

    def poll(data, actions):
        assert data['profile'] == credential
        if data['stage'] == 'register':
            return {
                **data,
                'stage': 'login',
                'url': 'https://accounts.feishu.cn/oauth/v1/device/verify?user_code=demo',
            }
        return {**identity, 'credential': credential}

    def invoke(profile, args, *, write=False):
        assert profile == credential
        calls.append((args, write))
        if args[0] == 'api':
            if args[2].endswith('user_info'):
                return {'ok': True, 'data': {'open_id': 'ou_test'}}
            if args[2].endswith('messages'):
                return {'ok': True, 'data': {'message_id': 'om_test'}}
            if args[2].endswith('records'):
                return {'ok': True, 'data': {'record': {'record_id': 'rec1234'}}}
            return {'ok': True, 'data': {'items': [{'summary': '提交周报'}]}}
        return {
            'ok': True,
            'identity': 'user',
            'data': {'result': '日程样例', 'access_token': credential},
        }

    def unexpected(*args, **kwargs):
        pytest.fail('CLI 模式禁止回退到旧版 HTTP 请求')

    monkeypatch.setattr(work_apps, '_request', unexpected)
    monkeypatch.setattr(lark_runtime, 'available', lambda: True)
    monkeypatch.setattr(lark_login, 'begin', start)
    monkeypatch.setattr(lark_login, 'poll', poll)
    monkeypatch.setattr(
        lark_login,
        'disconnect',
        lambda ref: calls.append(('disconnect', ref == credential)),
    )
    monkeypatch.setattr(lark_runtime, 'status', lambda profile: identity.copy())
    monkeypatch.setattr(lark_runtime, 'run', invoke)
    return credential, identity, calls


def connect(member, rev):
    start = ok(member.post(BASE + '/feishu/connect', json={'revision': rev, 'personal_app': True}))
    assert start['stage'] == 'register' and 'profile' not in start and 'job' not in start
    poll = BASE + '/operations/' + start['operation_id'] + '/feishu'
    assert ok(member.post(poll))['stage'] == 'login'
    assert ok(member.post(poll))['status'] == 'done'
    assert ok(member.post(poll))['status'] == 'done'
    return lookup(member, 'feishu')['connection']['id']


@pytest.mark.parametrize('status,code', [(401, 'MODEL_AUTH_FAILED'), (403, 'MODEL_ACCESS_DENIED')])
def test_feishu_planner_access_failure(environment, owner_engine, monkeypatch, cli, status, code):
    admin, member, model, conv = setup(environment)
    _, _, calls = cli
    rev = configure(admin, 'feishu', model_ids=[model['id']])
    binding = connect(member, rev)
    ref = ok(member.post(BASE + '/feishu/read', json={
        'connection_id': binding, 'action': 'lark-shared', 'resource': '',
    }))
    attempts = []

    def reject(request):
        attempts.append(request.method)
        return httpx.Response(status, text='private-upstream-error')

    isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, reject)
    ident = ok(member.post(f'/api/v1/conversations/{conv}/task-runs', json={
        'client_request_id': str(uuid4()), 'content': '查看日历', 'integration_source_id': ref['id'],
    }), 201)['id']
    work(owner_engine)
    run = get(member, ident)
    assert (run['last_error_code'], run['rounds'], run['actions']) == (code, 0, [])
    assert run['feishu_redraft'] == {
        'binding_id': binding, 'skill': 'lark-shared', 'model_id': model['id'],
        'model_changed': False, 'workspace_id': None,
    }
    assert 'private-upstream-error' not in str(run)
    assert attempts == ['POST'] and not calls
    assert member.patch('/api/v1/model-configs/' + model['id'], json=model).status_code == 403
    ok(admin.patch('/api/v1/model-configs/' + model['id'], json={**model, 'temperature': 0.125}))
    assert member.get('/api/v1/task-runs/' + ident).status_code == 403
    assert model['id'] not in lookup(member, 'feishu')['approved_model_ids']


def test_feishu_reapproval_requires_same_approved_target_and_revision(environment, cli):
    admin, member, model, _ = setup(environment)
    rev = configure(admin, 'feishu', model_ids=[model['id']])
    binding = connect(member, rev)
    path = '/api/v1/model-configs'

    def current():
        return next(m for m in ok(admin.get(path))['items'] if m['id'] == model['id'])

    original = current()
    approval = original['feishu_renewal']
    assert approval['members'] == 0 and approval['actions'] == 39
    edit = path + '/' + model['id']
    body = {**model, 'api_key': secrets.token_urlsafe(), 'reapprove_feishu_revision': approval['revision']}
    assert member.patch(edit, json=body).status_code == 403
    for changes in (
        {'model_name': 'other-model'}, {'base_url': 'https://other.test/v1'}, {'provider': 'ollama'},
        {'api_key': None}, {'api_key': None, 'clear_api_key': True}, {'model_type': 'embedding'},
    ):
        assert admin.patch(edit, json={**body, **changes}).status_code == 422
    assert current() == original
    ok(admin.patch(edit, json={**body, 'temperature': 0.1}))
    assert current()['feishu_renewal']['revision'] != approval['revision']
    assert admin.patch(edit, json=body).status_code == 409
    item = lookup(member, 'feishu')
    assert item['connection']['id'] == binding and item['connection']['status'] == 'connected'
    assert item['approved_model_ids'] == [model['id']] and item['revision'] == rev
    body['reapprove_feishu_revision'] = current()['feishu_renewal']['revision']
    configure(admin, 'feishu', model_ids=[model['id']], approved_actions=['lark-shared'])
    assert admin.patch(edit, json=body).status_code == 409
    configure(admin, 'feishu', model_ids=[])
    assert 'feishu_renewal' not in current()
    assert admin.patch(edit, json=body).status_code == 409
    assert not lookup(member, 'feishu')['approved_model_ids']


def test_directory_and_fixed_cli_actions(cli, environment):
    admin, member, model, _ = setup(environment)
    assert lookup(member, 'feishu') is None
    admin_entry = lookup(admin, 'feishu', True)
    assert (admin_entry['auth_mode'], admin_entry['cli_ready']) == ('cli', True)
    assert len(admin_entry['actions']) == 39 and len(admin_entry['cli_skills']) == 28
    rev = configure(admin, 'feishu', model_ids=[model['id']])
    binding = connect(member, rev)
    profile, identity, calls = cli
    assert profile not in str(lookup(member, 'feishu'))
    for skill in lark_catalog.skills():
        ref = ok(
            member.post(
                BASE + '/feishu/read',
                json={'connection_id': binding, 'action': skill['key'], 'resource': ''},
            )
        )
        assert skill['key'] in ref['source'] and '确认' in ref['text']
    assert not calls
    ref = ok(
        member.post(
            BASE + '/feishu/read',
            json={'connection_id': binding, 'action': 'read_tasks', 'resource': 'mine'},
        )
    )
    assert '提交周报' in ref['text'] and calls[-1][0][:3] == [
        'api',
        'GET',
        '/open-apis/task/v2/tasks',
    ]
    service = work_apps.services()['feishu']
    for action, target, content in (
        ('send_self', 'self', '仅测试'),
        (
            'append_record',
            'https://demo.feishu.cn/base/abc123456?table=tblExample',
            '{"项目":"测试"}',
        ),
    ):
        result = work_apps.write(
            service,
            profile,
            action,
            target,
            content,
            str(uuid4()),
            expected_subject=identity['subject'],
        )
        assert result['receipt'] and calls[-1][1] is True
    assert len(calls) == 4
    identity['subject'] = 'changed'
    assert (
        member.post(
            BASE + '/feishu/read',
            json={'connection_id': binding, 'action': 'read_tasks', 'resource': 'mine'},
        ).status_code
        == 409
    )
    assert len(calls) == 4
    ok(member.post(BASE + '/feishu/disconnect', json={'connection_id': binding}))
    assert calls[-1] == ('disconnect', True)


@pytest.mark.parametrize(
    'skill,argv,write,outcome',
    [
        ('lark-shared', ['calendar', '+agenda'], False, 'ok'),
        ('lark-calendar', ['calendar', '+agenda'], False, 'denied'),
        ('lark-calendar', ['calendar', '+agenda'], False, 'changed'),
        (
            'lark-im',
            ['im', '+messages-send', '--user-id', 'ou_test', '--text', '测试回执超时'],
            True,
            'unknown',
        ),
        (
            'lark-im',
            ['im', '+messages-send', '--user-id', 'ou_test', '--text', '模拟写入后进程中断'],
            True,
            'interrupted',
        ),
        (
            'lark-im',
            [
                'im',
                '+messages-send',
                '--user-id',
                'ou_test',
                '--text',
                '仅用于本地审批测试',
            ],
            True,
            'ok',
        ),
        (
            'lark-calendar',
            ['calendar', '+delete', '--calendar-id', 'demo', '--event-id', 'example'],
            True,
            'ok',
        ),
    ],
)
def test_planner_cli_once(environment, owner_engine, monkeypatch, cli, skill, argv, write, outcome):
    admin, member, model, conv = setup(environment)
    profile, _, calls = cli
    rev = configure(
        admin,
        'feishu',
        approved_actions=sorted({skill, 'lark-calendar'}),
        model_ids=[model['id']],
    )
    binding = connect(member, rev)
    assert {s['key'] for s in lookup(member, 'feishu')['cli_skills']} == {
        skill,
        'lark-calendar',
    }
    ref = ok(
        member.post(
            BASE + '/feishu/read',
            json={'connection_id': binding, 'action': skill, 'resource': '本地验证'},
        )
    )
    isolated_worker(monkeypatch, environment)
    contexts = []

    def decide(request):
        data = json.loads(request.content)
        context = json.loads(data['messages'][1]['content'])
        contexts.append(context)
        if '独立交付检查员' in data['messages'][0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        if not context['tasks']:
            return reply({'action': 'plan', 'summary': '飞书任务', 'tasks': PLAN})
        if skill == 'lark-shared' and 'lark_reference' not in str(context['observations']) and not calls:
            return reply(
                {
                    'action': 'tool',
                    'name': 'lark_reference',
                    'summary': '读取飞书日程说明',
                    'arguments': {'key': 'lark-calendar', 'path': 'SKILL.md'},
                }
            )
        if not calls:
            return reply(
                {
                    'action': 'tool',
                    'name': 'lark_cli',
                    'summary': '执行本次飞书任务',
                    'arguments': {'argv': argv},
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
        return reply(
            {
                'action': 'reflect',
                'summary': '核对结果',
                'arguments': {'candidate': '已取得日程样例。'},
            }
        )

    mocked(monkeypatch, decide)
    ident = ok(
        member.post(
            f'/api/v1/conversations/{conv}/task-runs',
            json={
                'client_request_id': str(uuid4()),
                'content': '按指定技能完成任务',
                'integration_source_id': ref['id'],
            },
        ),
        201,
    )['id']
    work(owner_engine)
    run = get(member, ident)
    if run['status'] == 'waiting_plan':
        respond(member, run, 'approve')
        work(owner_engine)
        run = get(member, ident)
    assert (run['status'], run['last_error_code']) == ('waiting_tool', None)
    assert not calls
    pending = run['state']['pending']
    auth = pending['authorization']
    assert pending['arguments']['argv'] == argv and auth['scope']['account_label'] == '演示成员'
    assert auth['scope']['skill'] == skill and auth['scope']['effect'] == ('write' if write else 'read')
    assert auth['restricted'] is True and 'profile' not in auth['scope']
    route = f'/api/v1/task-runs/{ident}/respond'
    payload = {'revision': run['revision'], 'decision': 'allow_once'}
    assert member.post(route, json=payload).status_code == 409
    assert member.post(route, json={**payload, 'decision': 'allow_run'}).status_code == 422
    payload['confirmation_digest'] = auth['arguments_sha256']
    if outcome == 'denied':
        respond(member, run, 'deny')
        work(owner_engine)
        assert get(member, ident)['last_error_code'] == 'CAPABILITY_DENIED'
        assert not calls
        return
    if outcome == 'changed':
        cli[1]['subject'] = 'changed'
    if outcome in ('unknown', 'interrupted'):

        def no_receipt(*args, **kwargs):
            calls.append('attempt')
            if outcome == 'interrupted':
                raise TimeoutError
            raise work_apps.AdapterError('unknown')

        monkeypatch.setattr(lark_runtime, 'run', no_receipt)
    ok(member.post(route, json=payload))
    assert member.post(route, json=payload).status_code == 409
    work(owner_engine)
    run = get(member, ident)
    if outcome == 'changed':
        assert run['last_error_code'] == 'INTEGRATION_REVOKED'
        assert not calls
        return
    if outcome in ('unknown', 'interrupted'):
        assert run['last_error_code'] == 'LARK_OUTCOME_UNKNOWN' and not run['can_retry']
        assert member.post(f'/api/v1/task-runs/{ident}/retry').status_code == 409
        assert calls == ['attempt']
        return
    assert (run['status'], run['last_error_code']) == ('completed', None)
    assert calls == [([*argv, '--as', 'user'] + (['--yes'] if '+delete' in argv else []), write)]
    assert any('日程样例' in str(ctx['observations']) for ctx in contexts)
    assert profile not in str(contexts) + str(run)
    assert any(ctx['request']['connector']['manual']['content'] for ctx in contexts)
    ok(member.post(BASE + '/feishu/disconnect', json={'connection_id': binding}))
    assert member.get(f'/api/v1/task-runs/{ident}').status_code == 403


@pytest.mark.parametrize(
    'argv',
    [
        ['auth', 'status'],
        ['config', 'show'],
        ['api', 'GET', '/open-apis/example'],
        ['im', '+messages-send', '--text', '@secret'],
        ['calendar', '+agenda', '--as', 'bot'],
        ['calendar', '+agenda', '--profile', 'other'],
        ['drive', '+upload'],
        ['apps', '+git-credential-init'],
        ['calendar', '+delete', '--yes'],
        ['event', 'consume'],
        ['calendar', '+agenda', '--output', '/tmp/file'],
        ['calendar', '+agenda', '--end', '--debug'],
        ['im', '+messages-send', '--file', 'demo'],
        ['calendar', '+agenda', '--start', 'x', '--start', 'y'],
        ['im', '+messages-send', '--text', 'file:///sample'],
        ['docs', '+create', '--content', '![media](http://example.com/x)'],
    ],
)
def test_cli_rejects_unsafe_argv(argv):
    with pytest.raises(work_apps.AdapterError):
        lark_tools.command(argv, {'im', 'calendar', 'drive', 'event', 'apps', 'docs'})


def test_domain_and_flag_validation():
    assert lark_tools.command(['schema', 'calendar.events.get'], {'calendar'})[0] == 'schema'
    assert (
        lark_tools.command(
            ['base', '+record-batch-create', '--json', '{"create_records":[{}]}'],
            {'base'},
        )[0]
        == 'write'
    )
    assert lark_tools.command(['event', 'list'], {'event'})[1][-1] == '--json'
    assert lark_tools.domains('lark-workflow-standup-report') == {'calendar', 'task'}
    with pytest.raises(work_apps.AdapterError):
        lark_tools.command(['calendar', '+agenda'], {'im'})
