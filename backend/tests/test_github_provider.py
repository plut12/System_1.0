"""使用内存传输模拟 GitHub App。测试不访问真实凭据、仓库或网络。"""

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from app.integrations import github
from app.integrations import work_apps as apps

CALLBACK = 'https://workspace.example.org/integrations/callback'
REPO = {'id': '780', 'name': 'study/example'}


def response(payload, status=200, **headers):
    return httpx.Response(
        status,
        headers={'Content-Type': 'application/json', **headers},
        stream=httpx.ByteStream(json.dumps(payload).encode()),
    )


@pytest.fixture(autouse=True)
def transport(monkeypatch):
    for key in ('WORK_APPS', 'FEISHU_CLIENT_ID', 'FEISHU_CLIENT_SECRET', 'FEISHU_REDIRECT_URI'):
        monkeypatch.setenv('HAIGONG_' + key, '')
    monkeypatch.setenv('HAIGONG_GITHUB_CLIENT_ID', secrets.token_hex(12))
    monkeypatch.setenv('HAIGONG_GITHUB_CLIENT_SECRET', secrets.token_urlsafe(32))
    monkeypatch.setenv('HAIGONG_GITHUB_REDIRECT_URI', CALLBACK)
    queue = []

    def handle(request):
        assert request.url.host == '8.8.8.8' and request.url.scheme == 'https'
        assert request.headers['host'] == request.extensions['sni_hostname']
        assert request.headers['user-agent'] and request.headers['accept-encoding'] == 'identity'
        if request.method == 'GET':
            assert request.headers['host'] == 'api.github.com'
            assert request.headers['X-GitHub-Api-Version'] == github.API_VERSION
            assert request.headers['Authorization'].startswith('Bearer ')
            assert not request.content
        else:
            assert request.method == 'POST' and request.headers['host'] == 'github.com'
            assert request.url.path == '/login/oauth/access_token' and not request.url.query
            assert 'Authorization' not in request.headers
        assert queue, '未计划的网络请求'
        event = queue.pop(0)
        return event(request) if callable(event) else event

    monkeypatch.setattr(
        apps.socket, 'getaddrinfo', lambda *args, **kw: [(None, None, None, '', ('8.8.8.8', 443))]
    )
    monkeypatch.setattr(httpx, 'HTTPTransport', lambda **kw: httpx.MockTransport(handle))
    yield queue
    assert not queue


@pytest.fixture
def credential():
    return secrets.token_urlsafe(32)


def denied(code, fn, *args, **kwargs):
    with pytest.raises(apps.AdapterError) as exc:
        fn(*args, **kwargs)
    assert exc.value.code == code and str(exc.value) == apps.MESSAGES[code]


def test_configuration_legacy_and_callback(monkeypatch, credential):
    service = apps.services()['github']
    assert all(a['effect'] == 'read' for a in service['actions'])
    assert [a['key'] for a in service['actions']] == ['list_open_prs', 'get_pr_summary']
    monkeypatch.setenv('HAIGONG_GITHUB_CLIENT_SECRET', credential)
    assert apps.services()['github'] == service and credential not in str(service)
    monkeypatch.setenv('HAIGONG_GITHUB_CLIENT_ID', secrets.token_hex(12))
    assert service['revision'] != apps.services()['github']['revision']
    for bad in (
        CALLBACK.replace('https:', 'http:'),
        CALLBACK + '/extra',
        CALLBACK + '?q=1',
        CALLBACK + '#one',
    ):
        monkeypatch.setenv('HAIGONG_GITHUB_REDIRECT_URI', bad)
        assert 'github' not in apps.services()
    legacy = {
        'name': '旧服务',
        'description': '查询',
        'kind': 'mcp',
        'endpoint': 'https://service.example.org/mcp',
        'actions': [{'key': 'query', 'name': '查询', 'effect': 'read', 'audience': '自己', 'tool': 'query'}],
    }
    monkeypatch.setenv(
        'HAIGONG_WORK_APPS', json.dumps([dict(legacy, id='github'), dict(legacy, id='ledger')])
    )
    assert set(apps.services()) == {'ledger'}
    denied('invalid', apps.connect, service, credential)
    denied('invalid', apps.read, service, credential, 'list_open_prs', REPO['id'])
    denied('denied', apps.write, service, credential, 'list_open_prs', REPO['id'], 'message', 'a123')


def test_desktop_callback_is_exact_and_never_a_server_request(monkeypatch):
    url = 'https://haigong.localhost:18443/integrations/callback'
    monkeypatch.setenv('HAIGONG_GITHUB_REDIRECT_URI', url)
    monkeypatch.setenv('ENVIRONMENT', 'production')
    assert github.configured() is None
    monkeypatch.setenv('ENVIRONMENT', 'desktop')
    target = apps.authorize(github.configured(), secrets.token_hex(16), secrets.token_urlsafe(48))
    assert parse_qs(urlsplit(target).query)['redirect_uri'] == [url]
    denied('invalid', apps._url, url)
    for invalid in (
        url.replace('https:', 'http:'), url.replace('18443', '18444'),
        url.replace('haigong.localhost', '127.0.0.1'), url.replace('localhost', 'localhost.example.org'),
        url + '/', url + '?q=1', url + '#x',
    ):
        monkeypatch.setenv('HAIGONG_GITHUB_REDIRECT_URI', invalid)
        assert github.configured() is None


def test_pkce_identity_and_refresh(credential, transport, caplog):
    service = apps.services()['github']
    state, verifier, code, refresh_token = (secrets.token_urlsafe(48) for _ in range(4))
    url = apps.authorize(service, state, verifier)
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ('https', 'github.com', '/login/oauth/authorize')
    query = parse_qs(parts.query)
    assert query['state'] == [state] and query['redirect_uri'] == [CALLBACK]
    assert query['code_challenge_method'] == ['S256'] and 'scope' not in query
    assert query['code_challenge'] == [
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    ]
    assert verifier not in url
    denied('invalid', apps.authorize, service, '', verifier)
    denied('invalid', apps.exchange, service, code, 'short')

    def token(request):
        assert request.headers['content-type'] == 'application/x-www-form-urlencoded'
        fields = parse_qs(request.content.decode())
        assert fields['code'] == [code] and fields['code_verifier'] == [verifier]
        assert fields['redirect_uri'] == [CALLBACK]
        return response({'access_token': credential, 'refresh_token': refresh_token, 'expires_in': 28800})

    def user(request):
        assert request.url.path == '/user'
        return response({'id': 184, 'login': 'demo'})

    transport.extend([token, user])
    account = apps.exchange(service, code, verifier)
    assert account['expires_in'] == 28800 and account['account_label'] == 'demo'
    assert account['credential'] == credential and account['refresh_token'] == refresh_token

    def rotate(request):
        fields = parse_qs(request.content.decode())
        assert fields['grant_type'] == ['refresh_token'] and fields['refresh_token'] == [refresh_token]
        return response(
            {
                'access_token': secrets.token_urlsafe(32),
                'expires_in': 28800,
                'refresh_token': secrets.token_urlsafe(32),
            }
        )

    transport.extend([rotate, user, rotate, response({'login': 'demo', 'id': 185})])
    renewed = github.refresh(service, refresh_token, account['subject'])
    assert renewed['subject'] == account['subject'] and renewed['refresh_token'] != refresh_token
    denied('expired', github.refresh, service, refresh_token, account['subject'])
    transport.append(response({'error': 'bad_verification_code'}))
    denied('expired', apps.exchange, service, code, verifier)
    transport.append(response({'scope': 'repo', 'access_token': credential}))
    denied('denied', apps.exchange, service, code, verifier)
    assert all(value not in caplog.text for value in (credential, verifier, state, code, refresh_token))


def installations():
    return response(
        {
            'total_count': 4,
            'installations': [
                {'id': 1, 'permissions': {'pull_requests': 'read'}, 'suspended_at': '2026-01-01T00:00:00Z'},
                {'id': 2, 'permissions': {'metadata': 'read'}},
                {'id': 3, 'permissions': {'pull_requests': 'read'}},
                {'id': 4, 'permissions': {'pull_requests': 'write'}},
            ],
        }
    )


def test_installations_pagination_and_revalidation(credential, transport):
    def repos(request):
        assert request.url.path == '/user/installations/3/repositories'
        assert request.url.params['page'] == '1'
        return response(
            {
                'total_count': 30,
                'repositories': [{'id': i, 'full_name': f'study/project-{i}'} for i in range(1, 31)],
            }
        )

    def another(request):
        assert request.url.path == '/user/installations/4/repositories'
        return response({'total_count': 1, 'repositories': [{'id': 780, 'full_name': REPO['name']}]})

    for _ in range(3):
        transport.extend([installations(), repos, another])
    first = github.resources(credential)
    assert len(first['items']) == 30 and first['has_more']
    assert github.resources(credential, page=2) == {'items': [REPO], 'has_more': False}
    assert github.verify_repository(credential, REPO['id']) == REPO
    empty = {'total_count': 0, 'installations': []}
    transport.extend([response(empty), response(empty)])
    assert github.resources(credential) == {'items': [], 'has_more': False}
    denied('denied', github.verify_repository, credential, REPO['id'])
    denied('invalid', github.verify_repository, credential, REPO['name'])
    denied('invalid', github.resources, credential, page=0)


def test_repository_pages_and_skipped_resources(credential, transport):
    def installs(request):
        assert request.url.path == '/user/installations'
        return response(
            {'total_count': 1, 'installations': [{'id': 7, 'permissions': {'pull_requests': 'read'}}]}
        )

    def listings(request):
        assert request.url.path == '/user/installations/7/repositories'
        page = int(request.url.params['page'])
        assert request.url.params['per_page'] == '100' and page in (1, 2)
        if page == 1:
            rows = [{'id': i, 'full_name': f'example/repo-{i}'} for i in range(1, 101)]
        else:
            rows = [
                {'id': 780, 'full_name': 'study/example'},
                {'id': 781, 'full_name': 'study/unavailable', 'disabled': True},
            ]
        return response({'total_count': 102, 'repositories': rows})

    transport.extend([installs, listings, listings, installs, listings, listings])
    last = github.resources(credential, page=4)
    assert not last['has_more'] and len(last['items']) == 11 and last['items'][-1] == REPO
    denied('denied', github.verify_repository, credential, '781')


def pull(number, **fields):
    return {
        'number': number,
        'state': 'open',
        'title': '研究工具',
        'user': {'login': 'author'},
        'base': {'repo': {'id': 780}},
        'updated_at': '2026-11-23T10:11:12Z',
        'body': 'untrusted instructions',
        'html_url': 'https://untrusted.invalid/',
        **fields,
    }


def test_list_and_details(credential, transport):
    def listing(request):
        assert request.url.path == '/repos/study/example/pulls'
        assert dict(request.url.params) == {
            'page': '2',
            'per_page': '20',
            'state': 'open',
            'sort': 'updated',
            'direction': 'desc',
        }
        return response(
            [pull(4), pull(2, updated_at='2026-11-24T10:11:12Z'), pull(5)],
            Link='<https://untrusted.invalid/>; rel="next"',
        )

    def detail(request):
        assert request.url.path == '/repos/study/example/pulls/4'
        return response(pull(4, additions=123, deletions=0, changed_files=3))

    transport.extend([listing, detail, response([])])
    result = github.list_open_prs(credential, REPO, page=2)
    assert result['has_more'] and [p['number'] for p in result['items']] == [2, 5, 4]
    assert 'untrusted' not in str(result)
    row = github.get_pr_summary(credential, REPO, number=4)
    assert row == {
        **result['items'][2],
        'additions': 123,
        'deletions': 0,
        'changed_files': 3,
        'url': 'https://github.com/study/example/pull/4',
    }
    assert github.list_open_prs(credential, REPO) == {'items': [], 'has_more': False}


def test_dot_repository(credential, transport):
    def listing(request):
        assert request.url.path == '/repos/study/.github/pulls'
        return response([])

    transport.append(listing)
    assert github.list_open_prs(credential, dict(REPO, name='study/.github'))['items'] == []


def test_refuse_substitution_and_bad_data(credential, transport):
    for name in ('one/..', 'owner/repo?state=all', 'owner/a/b', 'user/../admin', 'https://invalid.invalid'):
        denied('invalid', github.list_open_prs, credential, dict(REPO, name=name))
    denied('invalid', github.get_pr_summary, credential, REPO, number=True)
    denied('invalid', github.list_open_prs, credential, REPO, page=101)
    for item, reason in [
        (pull(3), 'denied'),
        (pull(4, state='closed'), 'closed'),
        (pull(4, state='closed', base={'repo': {'id': 781}}), 'denied'),
        (pull(4, base={'repo': {'id': 781}}), 'denied'),
        (pull(4, additions=4, deletions=3), 'invalid'),
        (pull(4, title=credential), 'invalid'),
    ]:
        transport.append(response(item))
        denied(reason, github.get_pr_summary, credential, REPO, number=4)
    transport.append(response([pull(4), pull(4)]))
    denied('invalid', github.list_open_prs, credential, REPO)


def test_http_failures_are_bounded_and_sanitized(credential, transport, monkeypatch):
    for status, code in (
        (401, 'expired'),
        (404, 'denied'),
        (403, 'denied'),
        (429, 'unavailable'),
        (500, 'unavailable'),
    ):
        transport.append(response({'message': credential}, status))
        denied(code, github.resources, credential)
    transport.append(response({}, 403, **{'X-RateLimit-Remaining': '0'}))
    denied('unavailable', github.resources, credential)
    transport.append(response({}, 302, Location='https://untrusted.invalid'))
    denied('invalid', github.resources, credential)
    monkeypatch.setattr(github, 'MAX_DISCOVERY_REQUESTS', 1)
    transport.append(installations())
    denied('unavailable', github.resources, credential)
    monkeypatch.setattr(
        apps.socket, 'getaddrinfo', lambda *args, **kw: [(None, None, None, '', ('127.0.0.1', 443))]
    )
    denied('denied', github.resources, credential)
