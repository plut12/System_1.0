"""集成服务 API 权限、一次授权和回执验收。仅替换外部传输，认证、RLS、审批使用真实实现。"""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations import work_apps
from app.models.entities import AuditLog, Message
from app.models.integrations import IntegrationAccount, IntegrationOperation
from app.services.integration_access import now

BASE = '/api/v1/integrations'


@pytest.fixture
def remote(monkeypatch):
    service = {
        'id': 'ledger',
        'name': '项目台账',
        'kind': 'openapi',
        'description': '查询与登记',
        'endpoint': 'https://ledger.example.org/v1',
        'actions': [
            {'key': 'read', 'name': '查询', 'effect': 'read', 'audience': '本人', 'path': '/items'},
            {'key': 'add', 'name': '新增', 'effect': 'create', 'audience': '项目组', 'path': '/create'},
            {'key': 'send', 'name': '通知', 'effect': 'send', 'audience': '项目群', 'path': '/notify'},
        ],
    }
    monkeypatch.setenv('HAIGONG_WORK_APPS', json.dumps([service]))
    monkeypatch.setenv('HAIGONG_FEISHU_CLIENT_ID', secrets.token_hex(12))
    monkeypatch.setenv('HAIGONG_FEISHU_CLIENT_SECRET', secrets.token_urlsafe(32))
    monkeypatch.setenv('HAIGONG_FEISHU_REDIRECT_URI', 'https://workspace.example.org/integrations/callback')
    state = SimpleNamespace(read_error=None, exchange_error=None, unknown=False, writes=[], reads=[], exchanges=0)

    def request(url, **kwargs):
        if url == work_apps.FEISHU + '/authen/v2/oauth/token':
            state.exchanges += 1
            if state.exchange_error:
                raise work_apps.AdapterError(state.exchange_error)
            return {
                'access_token': secrets.token_urlsafe(32),
                'expires_in': 7200,
                'scope': work_apps.DOC_SCOPE,
            }, None
        if url == work_apps.FEISHU + '/authen/v1/user_info':
            return {'code': 0, 'data': {'name': '连接用户', 'open_id': secrets.token_hex(16)}}, None
        assert url.startswith(service['endpoint'] + '/')
        if url.endswith('/me'):
            return {'subject': 'member', 'account_label': '台账用户', 'actions': ['read', 'add', 'send']}, None
        if '/items/' in url:
            state.reads.append(url.rsplit('/', 1)[-1])
            if state.read_error:
                raise work_apps.AdapterError(state.read_error)
            return {'text': getattr(state, 'content', '台账记录正文'), 'title': '项目台账'}, None
        assert url.endswith(('/create', '/notify'))
        state.writes.append(kwargs['body'])
        if state.unknown:
            raise work_apps.AdapterError('unavailable')
        return {'receipt': 'RECORD-1', 'request_id': kwargs['body']['request_id']}, None

    monkeypatch.setattr(work_apps, '_request', request)
    return state


def lookup(client, key='ledger', admin=False):
    response = client.get(BASE + ('/admin' if admin else ''))
    assert response.status_code == 200
    return next((item for item in response.json()['items'] if item['id'] == key), None)


def configure(admin, key='ledger', **changes):
    item = lookup(admin, key, True)
    payload = {
        'revision': item['revision'],
        'enabled': True,
        'approved_actions': [a['key'] for a in item['actions']],
        'member_ids': [],
        'model_ids': [],
    }
    result = admin.put(f'{BASE}/{key}/policy', json={**payload, **changes})
    assert result.status_code == 200
    return result.json()['revision']


def link(client, credential=None):
    item = lookup(client)
    result = client.post(
        BASE + '/ledger/connect',
        json={'credential': credential or secrets.token_urlsafe(32), 'revision': item['revision']},
    )
    assert result.status_code == 200
    return lookup(client)['connection']['id']


def test_admin_and_organization_scope(environment, remote):
    admin, member, other = [environment.client(n) for n in ('one_admin', 'one_member', 'two_member')]
    assert lookup(member) is None
    assert member.get(BASE + '/admin').status_code == 403
    item = lookup(admin, admin=True)
    assert set(item['actions'][0]) == {'key', 'effect', 'name', 'audience'}
    assert 'endpoint' not in item and '_bindings' not in item
    payload = {
        'enabled': True,
        'approved_actions': ['read'],
        'member_ids': [],
        'model_ids': [],
        'revision': item['revision'],
    }
    path = BASE + '/ledger/policy'
    assert member.put(path, json=payload).status_code == 403
    for change in [
        {'approved_actions': ['other']},
        {'model_ids': [str(uuid4())]},
        {'member_ids': [str(environment.accounts['two_member'].member_id)]},
    ]:
        assert admin.put(path, json={**payload, **change}).status_code == 422
    configure(admin, approved_actions=['read'], member_ids=[str(environment.accounts['one_member'].member_id)])
    assert admin.put(path, json=payload).status_code == 409
    assert lookup(admin) is None and lookup(other) is None
    assert [a['key'] for a in lookup(member)['actions']] == ['read']
    binding = link(member)
    use = {'connection_id': binding, 'action': 'read', 'resource': 'A101'}
    assert other.post(BASE + '/ledger/read', json=use).status_code == 403
    configure(environment.client('two_admin'))
    assert lookup(other)['connection'] is None
    link(other)
    assert other.post(BASE + '/ledger/read', json=use).status_code == 409
    assert not remote.reads
    assert member.post(BASE + '/ledger/read', json=use).status_code == 200
    configure(admin, enabled=False)
    assert member.post(BASE + '/ledger/read', json=use).status_code == 403
    assert remote.reads == ['A101']
    inactive = member.get(BASE).json()['unavailable']
    assert len(inactive) == 1 and inactive[0]['connection']['id'] == binding
    assert member.post(BASE + '/ledger/disconnect', json={'connection_id': binding}).status_code == 200
    assert member.get(BASE).json()['unavailable'] == []


def test_binding_revocation_and_credential_isolation(environment, owner_engine, remote, monkeypatch):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    configure(admin)
    credential = secrets.token_urlsafe(48)
    binding = link(member, credential)
    assert lookup(admin)['connection'] is None
    use = {'connection_id': binding, 'action': 'read', 'resource': 'P001'}
    path = BASE + '/ledger/read'
    for error, status in [('denied', 403), ('unavailable', 502), ('expired', 409)]:
        remote.read_error = error
        assert member.post(path, json=use).status_code == status
        assert lookup(member)['connection']['status'] == ('expired' if error == 'expired' else 'connected')
    remote.read_error = None
    assert member.post(path, json=use).status_code == 409
    replacement = link(member, credential)
    assert replacement != binding
    assert member.post(path, json=use).status_code == 409
    use['connection_id'] = replacement
    result = member.post(path, json=use)
    assert result.status_code == 200 and result.json()['text'] == '台账记录正文'
    owner = environment.accounts['one_member']
    with Session(owner_engine) as db:
        account = db.scalar(select(IntegrationAccount).where(IntegrationAccount.owner_id == owner.member_id))
        operation = db.get(IntegrationOperation, UUID(result.json()['id']))
        assert account.ciphertext and operation.ciphertext
        audited = list(db.scalars(select(AuditLog.details).where(AuditLog.org_id == owner.org_id)))
        exposed = str([audited, account.ciphertext, operation.ciphertext, member.get(BASE).json()])
        assert all(value not in exposed for value in (credential, '台账记录正文'))
    assert member.post(BASE + '/ledger/disconnect', json={'connection_id': binding}).status_code == 409
    assert member.post(BASE + '/ledger/disconnect', json={'connection_id': replacement}).status_code == 200
    assert lookup(member)['connection'] is None and member.post(path, json=use).status_code == 409
    with Session(owner_engine) as db:
        assert db.get(IntegrationOperation, UUID(result.json()['id'])).ciphertext is None
    link(member)
    new_manifest = work_apps.os.environ['HAIGONG_WORK_APPS'].replace('/items', '/records')
    monkeypatch.setenv('HAIGONG_WORK_APPS', new_manifest)
    assert lookup(member) is None and lookup(admin, admin=True)['stale']
    configure(admin)
    assert lookup(member)['connection']['status'] == 'expired'


def test_oauth_one_use_original_login_and_timeout(environment, owner_engine, remote):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    revision = configure(admin, 'feishu', approved_actions=['read_document'])

    def start():
        url = member.post(BASE + '/feishu/connect', json={'revision': revision}).json()['url']
        assert urlsplit(url).netloc == 'accounts.feishu.cn'
        return {'code': secrets.token_urlsafe(40), 'state': parse_qs(urlsplit(url).query)['state'][0]}

    previous, current = start(), start()
    callback = BASE + '/callback'
    assert member.post(callback, json=previous).status_code == 409
    assert admin.post(callback, json=current).status_code == 409
    assert environment.client('one_member').post(callback, json=current).status_code == 409
    assert remote.exchanges == 0
    assert member.post(callback, json=current).status_code == 200
    assert lookup(member, 'feishu')['connection']['status'] == 'connected'
    assert member.post(callback, json=current).status_code == 409
    assert remote.exchanges == 1
    expired = start()
    with Session(owner_engine) as db, db.begin():
        operation = db.scalar(
            select(IntegrationOperation).where(
                IntegrationOperation.owner_id == environment.accounts['one_member'].member_id,
                IntegrationOperation.kind == 'oauth',
                IntegrationOperation.status == 'ready',
            )
        )
        operation.expires_at = now() - timedelta(seconds=1)
    assert member.post(callback, json=expired).status_code == 409
    assert remote.exchanges == 1


def test_failed_oauth_exchange_also_consumes_state(environment, owner_engine, remote):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    revision = configure(admin, 'feishu', approved_actions=['read_document'])
    callback = BASE + '/callback'
    for attempt, (reason, status) in enumerate([('expired', 409), ('unavailable', 502)], 1):
        url = member.post(BASE + '/feishu/connect', json={'revision': revision}).json()['url']
        payload = {'code': secrets.token_urlsafe(40), 'state': parse_qs(urlsplit(url).query)['state'][0]}
        remote.exchange_error = reason
        failed = member.post(callback, json=payload)
        assert failed.status_code == status
        remote.exchange_error = None
        replay = member.post(callback, json={**payload, 'code': secrets.token_urlsafe(40)})
        assert replay.status_code == 409 and replay.json()['error']['code'] == 'INTEGRATION_CALLBACK_EXPIRED'
        assert remote.exchanges == attempt and lookup(member, 'feishu')['connection'] is None
    with Session(owner_engine) as db:
        rows = list(
            db.scalars(
                select(IntegrationOperation).where(
                    IntegrationOperation.owner_id == environment.accounts['one_member'].member_id,
                    IntegrationOperation.kind == 'oauth',
                )
            )
        )
        assert len(rows) == 2 and all(op.status == 'expired' and op.ciphertext is None for op in rows)


def reply(client, account, engine, **details):
    ident = client.post('/api/v1/conversations', json={'title': '连接器验收'}).json()['id']
    with Session(engine) as db, db.begin():
        msg = Message(
            org_id=account.org_id,
            conversation_id=UUID(ident),
            role='assistant',
            status='complete',
            content='可转交的普通回复',
            run_details=details,
        )
        db.add(msg)
        db.flush()
        return str(msg.id)


@pytest.mark.parametrize('unknown,action', [(False, 'add'), (True, 'send')])
def test_preview_confirm_once_and_unknown(environment, owner_engine, remote, unknown, action):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    other = environment.client('two_member')
    configure(admin)
    binding = link(member)
    account = environment.accounts['one_member']
    payload = {
        'connection_id': binding,
        'action': action,
        'target': 'P01',
        'content': '确认后的待办事项',
        'message_id': reply(member, account, owner_engine),
        'client_request_id': str(uuid4()),
    }
    preview = BASE + '/ledger/preview'
    for invalid in (
        reply(member, account, owner_engine, rag={'evidence_count': 1}),
        reply(other, environment.accounts['two_member'], owner_engine),
    ):
        assert member.post(preview, json={**payload, 'message_id': invalid}).status_code == 403
    first = member.post(preview, json=payload)
    assert first.status_code == 200
    op = first.json()
    assert op['action'] == action and op['target'] == 'P01' and op['content'] == payload['content']
    assert member.post(preview, json=payload).json()['id'] == op['id']
    assert member.post(preview, json={**payload, 'target': 'P02'}).status_code == 409
    path = BASE + '/operations/' + op['id']
    confirm = path + '/confirm'
    approval = {'digest': op['digest']}
    for caller in (other, admin):
        assert caller.get(path).status_code == 404
        assert caller.post(confirm, json=approval).status_code == 404
    assert member.post(confirm, json={'digest': '0' * 64}).status_code == 409
    assert member.post(confirm, json={**approval, 'content': '新内容'}).status_code == 422
    assert not remote.writes
    remote.unknown = unknown
    result = member.post(confirm, json=approval)
    assert result.status_code == 200
    record = result.json()
    assert record['status'] == ('unknown' if unknown else 'done')
    assert record['receipt'] == (None if unknown else 'RECORD-1')
    assert member.post(confirm, json=approval).json() == record
    assert member.get(path).json() == record
    assert member.get(BASE + '/operations').json()['items'] == [record]
    second = member.post(preview, json={**payload, 'client_request_id': str(uuid4())}).json()
    assert member.post(BASE + '/operations/' + second['id'] + '/confirm', json=approval).status_code == 409
    assert remote.writes == [{'target': 'P01', 'content': payload['content'], 'request_id': op['id']}]
    with Session(owner_engine) as db:
        assert db.get(IntegrationOperation, UUID(op['id'])).ciphertext is None
        events = list(
            db.scalars(
                select(AuditLog).where(AuditLog.org_id == account.org_id, AuditLog.action.like('integration.%'))
            )
        )
        assert {e.action for e in events} >= {'integration.preview', 'integration.approved', 'integration.outcome'}
        assert all(payload['content'] not in str(e.details) for e in events)


def test_pending_write_blocked_after_policy_change(environment, owner_engine, remote):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    configure(admin)
    payload = {
        'connection_id': link(member),
        'action': 'add',
        'target': 'P02',
        'content': '待办',
        'message_id': reply(member, environment.accounts['one_member'], owner_engine),
        'client_request_id': str(uuid4()),
    }
    preview = BASE + '/ledger/preview'
    op = member.post(preview, json=payload).json()
    configure(admin, approved_actions=['read'])
    result = member.post(BASE + '/operations/' + op['id'] + '/confirm', json={'digest': op['digest']})
    assert result.status_code in (403, 409)
    payload.update(connection_id=link(member), client_request_id=str(uuid4()))
    assert member.post(preview, json=payload).status_code == 403
    assert not remote.writes


def test_duplicate_windows_and_expired_preview(environment, owner_engine, remote):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    configure(admin)
    payload = {
        'connection_id': link(member),
        'action': 'add',
        'target': 'P03',
        'content': '待办',
        'message_id': reply(member, environment.accounts['one_member'], owner_engine),
    }

    def preview():
        result = member.post(BASE + '/ledger/preview', json={**payload, 'client_request_id': str(uuid4())})
        assert result.status_code == 200
        return result.json()

    other_tab = environment.client('one_member')

    def confirm(client, operation):
        return client.post(
            BASE + '/operations/' + operation['id'] + '/confirm', json={'digest': operation['digest']}
        )

    expired = preview()
    with Session(owner_engine) as db, db.begin():
        db.get(IntegrationOperation, UUID(expired['id'])).expires_at = now() - timedelta(seconds=1)
    assert confirm(member, expired).json()['status'] == 'expired' and not remote.writes
    first, second = preview(), preview()
    assert first['id'] != second['id'] and first['digest'] == second['digest']
    # 两个标签页分别预览同一内容，独立请求号也不能并发提交两次。
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [
            pool.submit(confirm, client, operation) for client, operation in ((member, first), (other_tab, second))
        ]
        statuses = [future.result(timeout=15).status_code for future in pending]
    assert sorted(statuses) == [200, 409]
    assert len(remote.writes) == 1
