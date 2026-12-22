"""公开检索与飞书业务串联。模型、飞书、外站均使用隔离替身。"""

import json
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.integrations import lark_guidance, lark_login, lark_runtime, work_apps
from app.integrations.models import ModelCallError
from app.modules.agents import loop_tools, research_budget, search_dates
from app.services import execution_policy, lark_search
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
from tests.test_integration_api import reply as sample_message
from tests.test_lark_tasks import cli, connect

__all__ = ['cli']


@pytest.mark.parametrize('alias', [['whoami'], ['auth', 'status'], ['lark-cli', 'auth', 'status', '--json']])
def test_identity_alias_is_scoped(alias):
    assert lark_guidance.normalize(alias, {'contact'}) == ['contact', '+get-user']
    with pytest.raises(ModelCallError):
        lark_guidance.normalize(alias, {'im'})
    with pytest.raises(ModelCallError):
        lark_guidance.normalize([*alias, '--profile', 'other'], {'contact'})


def test_routing_and_effective_manual():
    approved = {'lark-shared', 'lark-contact', 'lark-im', 'lark-workflow-standup-report'}
    guide = lark_guidance.reference('lark-shared', 'references/lark-shared-identity-and-permissions.md',
                                    0, {'im', 'contact'})
    assert '+get-user' in guide['content'] and 'whoami' not in guide['content']
    assert 'auth status' not in guide['content']
    assert '+get-user' not in lark_guidance.instructions({'im'})
    assert lark_guidance.resolve('lark-shared', approved, ['calendar', '+agenda']) == 'lark-workflow-standup-report'
    with pytest.raises(ModelCallError):
        lark_guidance.resolve('lark-shared', approved, ['calendar', '+delete'])
    with pytest.raises(ModelCallError):
        lark_guidance.resolve('lark-im', approved, ['contact', '+get-user'])
    with pytest.raises(ModelCallError):
        lark_guidance.resolve('lark-shared', approved - {'lark-contact'}, ['contact', '+get-user'])


def test_time_sources_budget_and_private_terms(monkeypatch):
    from datetime import UTC, datetime
    policy = execution_policy.OrganizationPolicy(allowed_sources=['arxiv', 'wikipedia'])
    monkeypatch.setattr(execution_policy, 'org_policy', lambda *_: (None, policy))
    run = SimpleNamespace(org_id=uuid4(), request={'content': '整理最近一周的资讯'}, state={},
                          created_at=datetime(2026, 12, 13, 17, tzinfo=UTC))
    window = ['2026-12-08', '2026-12-14']
    assert lark_search.parse(None, run, {'query': 'AI', 'days': 31})['_date_window'] == window
    assert lark_search.tool(None, run)['parameters']['properties']['source']['enum'] == ['arxiv']
    for values in [{'source': 'wikipedia'}, {'source': 'github'}, {'days': 99}, {'query': 'ou_candidate'},
                   {'query': 'abc@example.test'}, {'query': 'https://example.test'}, {'_date_window': window}]:
        with pytest.raises(ModelCallError):
            lark_search.parse(None, run, {'query': 'AI', **values})
    assert '202612071600 TO 202612141559' in search_dates.parameters('arxiv', {'search_query': 'AI'}, window)['search_query']
    assert search_dates.parameters('github', {'q': 'AI'}, window)['q'].endswith('created:2026-12-08..2026-12-14')
    assert search_dates.parameters('crossref', {}, window)['filter'].endswith('until-pub-date:2026-12-14')
    rows = [{'title': 'AI', 'url': 'https://example.test', 'published': stamp} for stamp in [
        '2026-12-07T16:00:00Z', '2026-12-14T16:00:00Z', None, {'date-parts': [[2026, 12]]},
        {'date-parts': [[2026, 12, 12]]}, '2026-12-07T15:59:59Z']]
    assert [r['published'] for r in search_dates.filter_items(rows, window)] == ['2026-12-12', '2026-12-08']
    assert research_budget.query_key({'query': 'AI'}) != research_budget.query_key({'query': 'AI', '_date_window': window})
    run.state['_lark_search_denied'] = True
    assert lark_search.tool(None, run) is None
    run.state.clear()
    policy.restricted_external = 'deny'
    assert lark_search.tool(None, run) is None
    policy.restricted_external = 'ask'
    policy.deny_effects = ['public_search']
    assert lark_search.tool(None, run) is None


def test_news_needs_evidence_and_search_exhaustion_keeps_feishu_delivery():
    state = {'_lark_delivery': True, 'approved_version': 1, 'plan_version': 1, 'protocol_version': 2}
    run = SimpleNamespace(request={'content': '整理过去七天 AI 资讯并发给自己'}, state=state)
    research_budget.initialize(state)
    for i in range(3):
        research_budget.record(state, {'query': str(i)}, {'items': []})
    assert not research_budget.allowed_tool(state, 'web_search')
    assert research_budget.allowed_tool(state, 'lark_cli')
    with pytest.raises(ModelCallError, match='公开来源'):
        lark_search.check_digest_sources(run)
    state['_research']['unique_sources'] = 1
    lark_search.check_digest_sources(run)


def test_self_identity_must_match(monkeypatch):
    monkeypatch.setattr(lark_runtime, 'is_profile', lambda _: True)
    monkeypatch.setattr(lark_runtime, '_json_command', lambda *args, **kwargs: {
        'brand': 'feishu', 'identity': 'user',
        'identities': {'user': {'available': True, 'status': 'ready', 'openId': 'ou_demo'}},
    })
    assert lark_runtime.self_recipient('isolated', work_apps._digest('ou_demo')) == 'ou_demo'
    assert 'ou_demo' not in str(lark_runtime.status('isolated'))
    with pytest.raises(work_apps.AdapterError):
        lark_runtime.self_recipient('isolated', work_apps._digest('ou_changed'))


def combined_fakes(monkeypatch, identity):
    requests = []

    def catalog(request):
        assert request.url.host == 'api.crossref.org'
        params = request.url.params
        assert params['query'] == 'artificial intelligence' and 'ou_test' not in str(request.url)
        end = date.fromisoformat(params['filter'].rsplit(':', 1)[1])
        requests.append(request.url.host)
        return httpx.Response(200, json={'message': {'items': [
            {'title': [title], 'URL': 'https://example.test/' + title, 'abstract': 'summary-' + title,
             'published': {'date-parts': [[stamp.year, stamp.month, stamp.day]]}}
            for title, stamp in [('recent', end), ('outdated', end - timedelta(days=7))]
        ]}})

    def client(**kwargs):
        assert not kwargs['trust_env'] and not kwargs['follow_redirects']
        return httpx.AsyncClient(transport=httpx.MockTransport(catalog), **kwargs)

    monkeypatch.setattr(loop_tools, 'httpx', SimpleNamespace(AsyncClient=client))
    monkeypatch.setattr(lark_runtime, '_current_user', lambda _: (identity.copy(), 'ou_test'))
    return requests


SEND_AS_USER = 'im:message.send_as_user'


def test_shortcut_uses_the_same_user_grant(environment, owner_engine, cli):
    admin, member, model, _ = setup(environment)
    rev = configure(admin, 'feishu', approved_actions=['send_self'], model_ids=[model['id']])
    cli[1]['granted_scopes'].remove(SEND_AS_USER)
    binding = connect(member, rev)
    preview = member.post(BASE + '/feishu/preview', json={
        'connection_id': binding, 'action': 'send_self', 'target': 'self', 'content': '仅模拟',
        'message_id': sample_message(member, environment.accounts['one_member'], owner_engine),
        'client_request_id': str(uuid4()),
    })
    assert preview.status_code == 409 and 'LARK_SEND_SCOPE_MISSING' in preview.text and not cli[2]


def test_only_grant_in_policy_can_be_supplemented(environment, cli):
    admin, member, model, _ = setup(environment)
    rev = configure(admin, 'feishu', approved_actions=['lark-calendar'], model_ids=[model['id']])
    cli[1]['granted_scopes'].remove(SEND_AS_USER)
    binding = connect(member, rev)
    assert 'missing_send_scopes' not in lookup(member, 'feishu')['connection']
    result = member.post(BASE + '/feishu/connect', json={
        'revision': rev, 'personal_app': True, 'send_grant': {'connection_id': binding, 'scopes': [SEND_AS_USER]},
    })
    assert result.status_code == 403 and not cli[2]


def staged_login(monkeypatch, cli, *, outcome='ok'):
    """Simulate a separate CLI login and verify which profile is active after the swap."""
    profile, identity, _ = cli
    staged = 'lark_' + uuid4().hex
    cleaned = []
    send = lark_runtime.run

    def begin_send(actions, original):
        assert original['credential'] == profile and SEND_AS_USER not in original['granted_scopes']
        assert 'lark-im' in actions
        return {'profile': staged, 'job': uuid4().hex, 'stage': 'login', 'interval': 0,
                'url': 'https://accounts.feishu.cn/oauth/v1/device/verify?user_code=demo'}

    def poll(data, actions):
        assert data['profile'] == staged and 'lark-im' in actions
        granted = set(identity['granted_scopes']) | {SEND_AS_USER}
        if outcome == 'partial':
            granted.remove(SEND_AS_USER)
        if outcome == 'reduced':
            granted.remove('task:task:read')
        if outcome == 'extra':
            granted.add('other:scope')
        result = {**identity, 'credential': staged, 'granted_scopes': sorted(granted)}
        if outcome == 'switched':
            result['subject'] = 'different'
        if outcome == 'ok':
            identity['granted_scopes'] = sorted(granted)
        return result

    def active_send(ref, args, *, write=False):
        assert ref == staged and cleaned == ['old'] and write
        return send(profile, args, write=write)

    monkeypatch.setattr(lark_login, 'begin_send', begin_send)
    monkeypatch.setattr(lark_login, 'poll', poll)
    monkeypatch.setattr(lark_login, 'disconnect', lambda value: cleaned.append('old' if value == profile else 'unexpected'))
    monkeypatch.setattr(lark_login, 'discard_staged', lambda value: cleaned.append('staged' if value == staged else 'unexpected'))
    monkeypatch.setattr(lark_runtime, 'run', active_send)
    return cleaned


def test_cancel_and_session_isolation(environment, monkeypatch, cli):
    admin, member, model, _ = setup(environment)
    rev = configure(admin, 'feishu', approved_actions=['lark-im'], model_ids=[model['id']])
    cli[1]['granted_scopes'].remove(SEND_AS_USER)
    binding = connect(member, rev)
    before = lookup(member, 'feishu')['connection']
    cleaned = staged_login(monkeypatch, cli)
    start = ok(member.post(BASE + '/feishu/connect', json={
        'revision': rev, 'personal_app': True, 'send_grant': {'connection_id': binding, 'scopes': [SEND_AS_USER]},
    }))
    path = BASE + '/operations/' + start['operation_id']
    assert environment.client('one_member').post(path + '/feishu').status_code == 404
    assert ok(member.post(path + '/cancel'))['status'] == 'cancelled'
    assert ok(member.post(path + '/feishu'))['status'] == 'cancelled'
    assert not cleaned and not cli[2] and lookup(member, 'feishu')['connection'] == before


@pytest.mark.parametrize('outcome,reason', [('partial', 'send_scope_missing'), ('switched', 'account_changed'),
                                            ('extra', 'scope_changed'), ('reduced', 'scope_changed')])
def test_rejected_supplement_preserves_old_login(environment, monkeypatch, cli, outcome, reason):
    admin, member, model, _ = setup(environment)
    rev = configure(admin, 'feishu', approved_actions=['lark-im'], model_ids=[model['id']])
    cli[1]['granted_scopes'].remove(SEND_AS_USER)
    binding = connect(member, rev)
    before = lookup(member, 'feishu')['connection']
    assert before['missing_send_scopes'] == [SEND_AS_USER]
    cleaned = staged_login(monkeypatch, cli, outcome=outcome)
    payload = {'revision': rev, 'personal_app': True}
    grant = {'connection_id': binding, 'scopes': [SEND_AS_USER]}
    for invalid in [{'connection_id': str(uuid4())}, {'scopes': ['unapproved:scope']}]:
        attempt = {**payload, 'send_grant': {**grant, **invalid}}
        assert member.post(BASE + '/feishu/connect', json=attempt).status_code == 409
    start = ok(member.post(BASE + '/feishu/connect', json={**payload, 'send_grant': grant}))
    assert 'original' not in start and 'profile' not in start
    result = ok(member.post(BASE + '/operations/' + start['operation_id'] + '/feishu'))
    assert result['status'] == 'expired' and result['reason'] == reason
    assert lookup(member, 'feishu')['connection'] == before and cleaned == ['staged'] and not cli[2]


@pytest.mark.parametrize('mode', ['success', 'deny', 'changed', 'deny_search', 'retry', 'partial', 'revoked', 'refused'])
def test_feishu_and_public_search(environment, owner_engine, monkeypatch, cli, mode):
    admin, member, model, conv = setup(environment)
    profile, identity, calls = cli
    rev = configure(admin, 'feishu', approved_actions=['lark-im', 'lark-contact', 'lark-shared'],
                    model_ids=[model['id']])
    if mode == 'partial':
        identity['granted_scopes'].remove(SEND_AS_USER)
    binding = connect(member, rev)
    source = ok(member.post(BASE + '/feishu/read', json={
        'connection_id': binding, 'action': 'lark-shared', 'resource': '',
    }))
    isolated_worker(monkeypatch, environment)
    requests = combined_fakes(monkeypatch, identity)
    steps = []
    invalid = []
    body = '本周 AI 研究 [recent](https://example.test/recent)'

    def decide(request):
        data = json.loads(request.content)
        ctx = json.loads(data['messages'][1]['content'])
        assert profile not in str(ctx)
        if '独立交付检查员' in data['messages'][0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        cli_info = ctx['request']['connector']
        if not ctx['tasks']:
            assert set(cli_info['loaded_skills']) == {'lark-im', 'lark-contact'}
            return reply({'action': 'plan', 'summary': '检索后发给本人', 'tasks': PLAN})
        if mode == 'retry' and len(invalid) < 3:
            invalid.append(True)
            return reply({'action': 'tool', 'name': 'lark_cli', 'summary': '查询身份',
                          'arguments': {'argv': ['auth', 'status', '--profile', 'must-not-appear']}})
        if not calls:
            return reply({'action': 'tool', 'name': 'lark_cli', 'summary': '查看本人身份',
                          'arguments': {'argv': ['whoami']}})
        if not steps:
            steps.append('search')
            return reply({'action': 'tool', 'name': 'web_search', 'summary': '核对一周资讯',
                          'arguments': {'query': 'artificial intelligence', 'source': 'crossref'}})
        if mode == 'deny_search':
            assert 'public_search' not in cli_info
        elif len(calls) == 1:
            assert 'summary-recent' in str(ctx['evidence']) and 'outdated' not in str(ctx)
            return reply({'action': 'tool', 'name': 'lark_cli', 'summary': '消息发送给本人',
                          'arguments': {'argv': ['im', '+messages-send', '--user-id', 'me', '--markdown', body]}})
        if ctx['tasks'][0]['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '结束', 'tasks': [{**PLAN[0], 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '核对', 'arguments': {'candidate': '已核对操作状态。'}})

    mocked(monkeypatch, decide)
    ident = ok(member.post(f'/api/v1/conversations/{conv}/task-runs', json={
        'client_request_id': str(uuid4()), 'content': '帮我整理下最新一周AI资讯，通过飞书消息发送给我自己',
        'integration_source_id': source['id'],
    }), 201)['id']
    route = f'/api/v1/task-runs/{ident}/respond'

    def run_worker():
        work(owner_engine)
        run = get(member, ident)
        assert run['status'] != 'failed' or mode in ('deny', 'changed', 'retry', 'refused'), (run['last_error_code'], run['events'][-1]['type'])
        return run

    def approve(run):
        payload = {'revision': run['revision'], 'decision': 'allow_once'}
        assert member.post(route, json=payload).status_code == 409
        payload['confirmation_digest'] = run['state']['pending']['confirmation_digest']
        assert member.post(route, json={**payload, 'decision': 'allow_run'}).status_code == 422
        ok(member.post(route, json=payload))
        assert member.post(route, json=payload).status_code == 409
        return run_worker()

    run = run_worker()
    if run['status'] == 'waiting_plan':
        respond(member, run, 'approve')
        run = run_worker()
    if mode == 'retry':
        assert run['last_error_code'] == 'TASK_TOOL_ARGUMENTS' and run['can_retry'] and not calls
        rejected = [e for e in run['events'] if e['type'] == 'action_rejected']
        assert len(rejected) == 3 and 'must-not-appear' not in str(run)
        assert all(e['action']['name'] == 'lark_cli' and e['action']['argument_fields'] == ['argv'] for e in rejected)
        ok(member.post(f'/api/v1/task-runs/{ident}/retry'))
        run = run_worker()
    pending = run['state']['pending']
    assert pending['arguments']['argv'] == ['contact', '+get-user']
    assert pending['authorization']['scope']['resolved_skill'] == 'lark-contact'
    assert not calls and not requests
    run = approve(run)
    pending = run['state']['pending']
    assert pending['name'] == 'web_search' and pending['arguments']['days'] == 7
    assert pending['authorization']['scope']['kind'] == 'feishu_search'
    assert len(calls) == 1 and not requests
    if mode == 'deny_search':
        respond(member, run, 'deny')
        assert run_worker()['status'] == 'completed'
        assert not requests and len(calls) == 1
        return
    run = approve(run)
    pending = run['state']['pending']
    assert pending['authorization']['scope']['resolved_skill'] == 'lark-im'
    assert pending['arguments']['argv'][-1] == body
    assert requests == ['api.crossref.org'] and len(calls) == 1
    if mode == 'refused':
        def reject(*args, **kwargs):
            calls.append('refused')
            raise work_apps.AdapterError('denied')

        monkeypatch.setattr(lark_runtime, 'run', reject)
        failed = approve(run)
        assert failed['last_error_code'] == 'LARK_DENIED' and not failed['can_retry']
        assert failed['actions'][-1]['status'] == 'failed' and len(calls) == 2
        return
    if mode == 'revoked':
        identity['granted_scopes'].remove(SEND_AS_USER)
        run = approve(run)
        assert run['status'] == 'waiting_tool' and len(calls) == 1
    if mode in ('partial', 'revoked'):
        card = run['state']['pending']
        assert card['allowed_decisions'] == ['deny']
        assert card['send_grant'] == {'connection_id': binding, 'scopes': [SEND_AS_USER]}
        blocked = member.post(route, json={'revision': run['revision'], 'decision': 'allow_once',
                                          'confirmation_digest': card['confirmation_digest']})
        assert blocked.status_code == 409 and 'LARK_SEND_SCOPE_MISSING' in blocked.text
        cleaned = staged_login(monkeypatch, cli)
        start = ok(member.post(BASE + '/feishu/connect', json={
            'revision': rev, 'personal_app': True, 'send_grant': card['send_grant']}))
        poll = BASE + '/operations/' + start['operation_id'] + '/feishu'
        assert ok(member.post(poll))['status'] == 'done'
        assert ok(member.post(poll))['status'] == 'done' and cleaned == ['old']
        connection = lookup(member, 'feishu')['connection']
        assert connection['id'] == binding and connection['missing_send_scopes'] == []
        run = get(member, ident)
        assert 'send_grant' not in run['state']['pending'] and run['status'] == 'waiting_tool'
        assert run['state']['pending']['arguments'] == pending['arguments'] and len(calls) == 1
    if mode == 'deny':
        respond(member, run, 'deny')
        assert run_worker()['last_error_code'] == 'CAPABILITY_DENIED' and len(calls) == 1
        return
    if mode == 'changed':
        monkeypatch.setattr(lark_runtime, '_current_user', lambda _: ({'subject': 'changed'}, 'ou_other'))
        assert approve(run)['last_error_code'] == 'INTEGRATION_REVOKED' and len(calls) == 1
        return
    assert approve(run)['status'] == 'completed'
    assert calls == [(['contact', '+get-user', '--as', 'user'], False),
                     (['im', '+messages-send', '--user-id', 'ou_test', '--markdown', body, '--as', 'user'], True)]
