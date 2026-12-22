"""本地协议验收。所有身份数据在内存中随机生成，网络与 DNS 都由测试替代。"""

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.integrations import work_apps as apps


def body(data, status=200, headers=None):
    return httpx.Response(
        status,
        headers={'Content-Type': 'application/json', **(headers or {})},
        stream=httpx.ByteStream(json.dumps(data).encode()),
    )


@pytest.fixture(autouse=True)
def transport(monkeypatch):
    for setting in ('WORK_APPS', 'FEISHU_CLIENT_ID', 'FEISHU_CLIENT_SECRET', 'FEISHU_REDIRECT_URI'):
        monkeypatch.setenv('HAIGONG_' + setting, '')
    queue = []

    def handle(request):
        assert request.url.host == '8.8.8.8' and request.url.scheme == 'https'
        assert request.headers['host'] == request.extensions['sni_hostname']
        assert request.headers['accept-encoding'] == 'identity'
        assert queue, '发生了未计划的额外请求'
        event = queue.pop(0)
        return event(request) if callable(event) else event

    monkeypatch.setattr(
        apps.socket, 'getaddrinfo', lambda *args, **kwargs: [(None, None, None, '', ('8.8.8.8', 443))]
    )
    monkeypatch.setattr(httpx, 'HTTPTransport', lambda **kwargs: httpx.MockTransport(handle))
    yield queue
    assert not queue, '有计划中的调用未发生'


@pytest.fixture
def credential():
    return secrets.token_urlsafe(32)


@pytest.fixture
def feishu(monkeypatch):
    monkeypatch.setenv('HAIGONG_FEISHU_CLIENT_ID', secrets.token_hex(12))
    monkeypatch.setenv('HAIGONG_FEISHU_CLIENT_SECRET', secrets.token_urlsafe(40))
    monkeypatch.setenv('HAIGONG_FEISHU_REDIRECT_URI', 'https://workspace.example.org/integrations/callback')
    return apps.services()['feishu']


def configure(monkeypatch, kind='openapi'):
    field = 'path' if kind == 'openapi' else 'tool'
    prefix = '/' if kind == 'openapi' else 'project.'
    manifest = [
        {
            'id': 'ledger',
            'kind': kind,
            'name': '项目台账',
            'description': '按编号读取或登记',
            'endpoint': 'https://ledger.example.org/v1',
            'actions': [
                dict(key='read', name='查询事项', effect='read', audience='本人', **{field: prefix + 'read'}),
                dict(key='add', name='新增事项', effect='create', audience='项目组', **{field: prefix + 'add'}),
            ],
        }
    ]
    monkeypatch.setenv('HAIGONG_WORK_APPS', json.dumps(manifest))
    return apps.services()['ledger']


def fails(code, call, *args):
    with pytest.raises(apps.AdapterError) as exc:
        call(*args)
    assert exc.value.code == code
    assert str(exc.value) == apps.MESSAGES[code]


def test_catalog_revision_and_separation(monkeypatch, feishu):
    assert len(feishu['revision']) == 64
    monkeypatch.setenv('HAIGONG_FEISHU_CLIENT_SECRET', secrets.token_urlsafe(32))
    assert apps.services()['feishu'] == feishu
    monkeypatch.setenv('HAIGONG_FEISHU_REDIRECT_URI', 'https://workspace.example.org/other')
    assert not apps.services()
    service = configure(monkeypatch)
    assert all(set(action) == {'name', 'key', 'effect', 'audience'} for action in service['actions'])
    raw = apps.os.environ['HAIGONG_WORK_APPS']
    monkeypatch.setenv('HAIGONG_WORK_APPS', raw.replace('/read', '/records'))
    assert apps.services()['ledger']['revision'] != service['revision']
    for malformed in [
        raw.replace('https://', 'http://'),
        raw.replace('/v1', '/v1?x=1'),
        raw.replace('/v1', '/v1/../api'),
        raw.replace('/add', '/read'),
        raw.replace('ledger.example.org', 'localhost'),
        raw.replace('ledger.example.org', '127.0.0.1'),
        raw.replace('ledger.example.org', 'login@ledger.example.org'),
        raw.replace('ledger.example.org', 'ledger.example.org:8080'),
        raw.replace('create', 'delete'),
        raw.replace('"add"', '"read"'),
        raw.replace('ledger', 'a' * 41),
        raw.replace('"id":', '"id":"a","id":'),
        '{',
    ]:
        monkeypatch.setenv('HAIGONG_WORK_APPS', malformed)
        assert not apps.services()


def test_authorization_and_read(feishu, transport, credential, caplog):
    state, verifier, code = (secrets.token_urlsafe(48) for _ in range(3))
    url = apps.authorize(feishu, state, verifier)
    assert urlsplit(url).netloc == 'accounts.feishu.cn'
    query = parse_qs(urlsplit(url).query)
    assert query['state'] == [state] and query['scope'] == ['docx:document:readonly']
    assert query['code_challenge_method'] == ['S256'] and verifier not in url
    assert query['code_challenge'] == [
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    ]

    def auth(request):
        assert request.url.path == '/open-apis/authen/v2/oauth/token'
        assert request.method == 'POST' and not request.url.query
        fields = json.loads(request.content)
        assert fields['code'] == code and fields['code_verifier'] == verifier
        assert fields['redirect_uri'] == query['redirect_uri'][0]
        return body({'code': 0, 'access_token': credential, 'expires_in': 7200, 'scope': apps.DOC_SCOPE})

    def profile(request):
        assert request.url.path == '/open-apis/authen/v1/user_info'
        assert request.headers['authorization'] == 'Bearer ' + credential
        return body({'code': 0, 'data': {'open_id': secrets.token_hex(16), 'name': '示例用户'}})

    doc_id = secrets.token_hex(12)
    link = 'https://tenant.feishu.cn/docx/' + doc_id
    transport.extend([auth, profile])
    account = apps.exchange(feishu, code, verifier)
    assert account['expires_in'] == 7200 and account['account_label'] == '示例用户'
    assert account['credential'] == credential

    def document(request):
        assert request.url.path == '/open-apis/docx/v1/documents/' + doc_id
        assert request.headers['host'] == 'open.feishu.cn' and not request.url.query
        return body({'code': 0, 'data': {'document': {'document_id': doc_id, 'title': '项目纪要'}}})

    def raw(request):
        assert request.url.path.endswith(doc_id + '/raw_content') and not request.url.query
        return body({'code': 0, 'data': {'content': '纪' * (apps.MAX_TEXT + 1)}})

    transport.extend([document, raw])
    result = apps.read(feishu, credential, 'read_document', link + '?from=share#first')
    assert result == {'title': '项目纪要', 'source': link, 'text': '纪' * apps.MAX_TEXT, 'truncated': True}
    assert all(value not in caplog.text for value in (credential, verifier, code, doc_id))


@pytest.mark.parametrize(
    'path',
    [
        'http://aaa.feishu.cn/docx/12345678',
        'https://aaa.feishu.cn/folder/12345678',
        'https://evil.example.org/docx/12345678',
        'https://evilfeishu.cn/docx/12345678',
        'https://aaa.feishu.cn/docx/12%2f345678',
        'https://aaa.feishu.cn@foo.org/docx/12345678',
    ],
)
def test_only_feishu_docx(feishu, path):
    fails('invalid', apps.normalize_resource, feishu, path)


def test_remote_errors_do_not_disclose_credentials(feishu, credential, transport, caplog):
    resource = 'https://docs.feishu.cn/docx/12345678'
    for status, result, code in [
        (401, 0, 'expired'),
        (403, 0, 'denied'),
        (200, 99991668, 'expired'),
        (200, 99991672, 'denied'),
        (503, 0, 'unavailable'),
        (302, 0, 'invalid'),
    ]:
        transport.append(body({'code': result, 'msg': credential}, status))
        fails(code, apps.read, feishu, credential, 'read_document', resource)
    assert credential not in caplog.text


@pytest.mark.parametrize(
    'address',
    ['127.0.0.1', '172.18.0.1', '169.254.169.254', '::1', '::ffff:127.0.0.1', '64:ff9b::a00:1', '224.0.0.1'],
)
def test_no_private_or_mixed_dns(address, monkeypatch, credential):
    service = configure(monkeypatch)
    monkeypatch.setattr(
        apps.socket,
        'getaddrinfo',
        lambda *a, **kw: [(None, None, None, '', ('8.8.8.8', 443)), (None, None, None, '', (address, 443))],
    )
    fails('denied', apps.connect, service, credential)


def test_openapi_requires_identity_and_receipt(credential, monkeypatch, transport):
    service = configure(monkeypatch)
    transport.append(body({'subject': 'member-id', 'account_label': '林工', 'actions': []}))
    fails('denied', apps.connect, service, credential)
    transport.append(body({'subject': 'member-id', 'account_label': '林工', 'actions': ['read']}))
    assert apps.connect(service, credential)['account_label'] == '林工'
    transport.append(body({'subject': 'member-id', 'account_label': '林工', 'actions': ['read', 'add']}))
    assert apps.connect(service, credential)['account_label'] == '林工'
    fails('denied', apps.read, service, credential, 'add', 'P01')
    fails('invalid', apps.read, service, credential, 'read', '../admin')
    fails('invalid', apps.connect, service, credential + '\r\n')
    transport.append(body({'title': '项目', 'text': '记录', 'source': 'https://unapproved.example.org/'}))
    result = apps.read(service, credential, 'read', 'P01')
    assert result == {
        'title': '项目',
        'text': '记录',
        'source': 'https://ledger.example.org/v1/read/P01',
        'truncated': False,
    }
    text, request_id = '新增一条事项', secrets.token_hex(16)
    args = service, credential, 'add', 'P01', text, request_id

    def write(request):
        assert request.method == 'POST' and request.url.path == '/v1/add'
        assert request.headers['idempotency-key'] == request_id
        assert json.loads(request.content) == {'target': 'P01', 'content': text, 'request_id': request_id}
        return body({'receipt': 'REC-1', 'request_id': request_id}, 201)

    def timeout(request):
        raise httpx.ReadTimeout(credential)

    transport.append(write)
    assert apps.write(*args) == {'receipt': 'REC-1'}
    for response in [
        timeout,
        body({'receipt': 'OK'}),
        body({'request_id': request_id}),
        body({'request_id': request_id, 'receipt': 'R01', 'status': 'pending'}),
        body({'request_id': request_id, 'receipt': 'R02', 'success': False}),
        body({'request_id': 'other', 'receipt': 'REC-2'}),
        body({'request_id': request_id, 'receipt': credential}),
        body({'request_id': request_id, 'receipt': 'REC-2'}, 202),
    ]:
        transport.append(response)
        fails('unknown', apps.write, *args)
    fails('denied', apps.write, service, credential, 'read', 'P01', text, request_id)


def test_reject_reflection_and_large_bodies(credential, monkeypatch, transport):
    service = configure(monkeypatch)
    for response in [
        body({'text': '\ud800'}),
        body({'text': credential}),
        body({'text': 'x' * apps.MAX_BYTES}),
        body({'text': '内容'}, headers={'content-encoding': 'gzip'}),
        body({'text': ''}),
    ]:
        transport.append(response)
        fails('invalid', apps.read, service, credential, 'read', 'P01')


def mcp_handshake(transport, *, mismatch=False):
    session = secrets.token_hex(12)

    def rpc(ident, **result):
        return {'id': ident, 'jsonrpc': '2.0', 'result': result}

    def tool(name, fields):
        schema = {
            'type': 'object',
            'required': fields,
            'properties': {field: {'type': 'string'} for field in fields},
        }
        return {'name': name, 'inputSchema': schema}

    def initialize(request):
        assert json.loads(request.content)['method'] == 'initialize' and 'mcp-session-id' not in request.headers
        return body(
            rpc(1, protocolVersion=apps.PROTOCOL, capabilities={'tools': {}}), headers={'Mcp-Session-Id': session}
        )

    def initialized(request):
        assert json.loads(request.content)['method'] == 'notifications/initialized'
        assert request.headers['mcp-session-id'] == session
        return httpx.Response(202)

    def listing(request):
        assert request.headers['mcp-protocol-version'] == apps.PROTOCOL
        assert json.loads(request.content)['method'] == 'tools/list'
        return body(
            rpc(
                2,
                tools=[
                    tool('project.read', ['url' if mismatch else 'resource']),
                    tool('project.add', ['target', 'request_id', 'content']),
                    tool('other', []),
                ],
            )
        )

    transport.extend([initialize, initialized, listing])


def test_mcp_protocol_bounded_discovery_and_sse(credential, monkeypatch, transport):
    service = configure(monkeypatch, 'mcp')
    mcp_handshake(transport)
    account = apps.connect(service, credential)
    assert credential not in str(account) and account['account_label'] == '个人 MCP 授权'
    fails('denied', apps.read, service, credential, 'other', 'P01')
    mcp_handshake(transport, mismatch=True)
    fails('invalid', apps.read, service, credential, 'read', 'P01')
    mcp_handshake(transport)

    def call(request):
        payload = json.loads(request.content)
        assert payload['method'] == 'tools/call'
        assert payload['params'] == {'name': 'project.read', 'arguments': {'resource': 'P01'}}
        data = {'jsonrpc': '2.0', 'id': 3, 'result': {'content': [{'type': 'text', 'text': '项目记录'}]}}
        stream = ': ping\r\n\r\ndata: {}\r\n\r\ndata: ' + json.dumps(data) + '\r\n\r\n'
        return httpx.Response(
            200, headers={'content-type': 'text/event-stream'}, stream=httpx.ByteStream(stream.encode())
        )

    transport.append(call)
    assert apps.read(service, credential, 'read', 'P01')['text'] == '项目记录'


def test_mcp_write_receipt(credential, monkeypatch, transport):
    service = configure(monkeypatch, 'mcp')
    request_id = secrets.token_hex(16)
    args = service, credential, 'add', 'P01', '登记事项', request_id
    mcp_handshake(transport)
    transport.append(body({'jsonrpc': '2.0', 'id': 3, 'result': {'content': [{'type': 'text', 'text': 'OK'}]}}))
    fails('unknown', apps.write, *args)
    mcp_handshake(transport)
    transport.append(
        body(
            {
                'jsonrpc': '2.0',
                'id': 3,
                'result': {'structuredContent': {'receipt': 'ENTRY-202', 'request_id': request_id}},
            }
        )
    )
    assert apps.write(*args) == {'receipt': 'ENTRY-202'}
