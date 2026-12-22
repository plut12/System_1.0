"""GitHub App 用户授权与只读 PR 查询。仓库选择固定到 GitHub 数字 ID。"""

import json
import os
import re
import time
from datetime import datetime
from itertools import islice
from urllib.parse import urlencode

from app.integrations import work_apps as apps
from app.integrations.work_apps import AdapterError, _check, _credential, _short

API = 'https://api.github.com'
AUTHORIZE = 'https://github.com/login/oauth/authorize'
TOKEN = 'https://github.com/login/oauth/access_token'
API_VERSION = '2026-03-10'
DESKTOP_CALLBACK = apps.DESKTOP_CALLBACK
REPO_PAGE_SIZE = 30
PR_PAGE_SIZE = 20
MAX_PAGES = 100
MAX_DISCOVERY_REQUESTS = 32
REPO_NAME = re.compile(r'[a-zA-Z0-9_-]{1,100}/(?!\.{1,2}$)[a-zA-Z0-9_.-]{1,100}')
REPO_ID = re.compile(r'[1-9][0-9]{0,18}')


def configured() -> dict | None:
    client = os.environ.get('HAIGONG_GITHUB_CLIENT_ID', '')
    secret = os.environ.get('HAIGONG_GITHUB_CLIENT_SECRET', '')
    redirect = os.environ.get('HAIGONG_GITHUB_REDIRECT_URI', '')
    try:
        _check(apps.IDENTIFIER.fullmatch(client))
        _credential(secret)
        apps.check_callback(redirect)
    except AdapterError:
        return None
    actions = [
        {'key': key, 'name': label, 'effect': 'read', 'audience': '仅本次选择的仓库'}
        for key, label in (
            ('list_open_prs', '列出开放的 PR'),
            ('get_pr_summary', '查看开放 PR 的变更规模'),
        )
    ]
    # 只有执行契约和授权配置会影响审批版本，文案与密钥轮换不会撤销已有审批。
    contract = [
        'github_app_user_v1',
        API_VERSION,
        client,
        redirect,
        [(a['key'], a['effect']) for a in actions],
    ]
    return {
        'id': 'github',
        'name': 'GitHub',
        'kind': 'github',
        'description': '只读查询选定仓库的开放 PR，查看作者、更新时间和代码变更规模。',
        'actions': actions,
        '_client': client,
        '_redirect': redirect,
        'revision': apps._digest(json.dumps(contract)),
    }


def authorize(service, state, challenge):
    return (
        AUTHORIZE
        + '?'
        + urlencode(
            {
                'client_id': service['_client'],
                'redirect_uri': service['_redirect'],
                'state': state,
                'code_challenge': challenge,
                'code_challenge_method': 'S256',
            }
        )
    )


def _get(credential, path, *, params=None, expect_list=False, deadline=None):
    # 路径来自下方的固定路由与严格校验后的名称。分页从不跟随远端给出的链接。
    _credential(credential)
    return apps._request(
        API + path,
        credential=credential,
        headers={
            'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': API_VERSION,
            'User-Agent': 'Haigong-Workspace',
        },
        params=params,
        expect_list=expect_list,
        response_header='Link',
        deadline=deadline,
    )


def _numeric_id(value):
    _check(type(value) is int and 0 < value < 2**63)
    return str(value)


def _token(service, fields):
    secret = os.environ.get('HAIGONG_GITHUB_CLIENT_SECRET')
    _credential(secret)
    reply, _ = apps._request(
        TOKEN,
        body={'client_id': service['_client'], 'client_secret': secret, **fields},
        headers={'User-Agent': 'Haigong-Workspace'},
        form=True,
        oauth=True,
    )
    _check(not reply.get('error'), 'expired')
    _check(reply.get('token_type', 'bearer') == 'bearer' and reply.get('scope', '') == '', 'denied')
    credential = reply.get('access_token')
    _credential(credential)
    expires = reply.get('expires_in')
    _check(expires is None or type(expires) is int and 0 < expires <= 31_536_000)
    refresh_token = reply.get('refresh_token')
    if refresh_token is not None:
        _credential(refresh_token)
        _check(expires is not None)
    profile, _ = _get(credential, '/user')
    identity = apps._identity(_numeric_id(profile.get('id')), profile.get('login'))
    sensitive = (
        credential,
        secret,
        refresh_token,
        fields.get('code'),
        fields.get('code_verifier'),
        fields.get('refresh_token'),
    )
    _check(all(not value or value not in identity['account_label'] for value in sensitive))
    result = {**identity, 'credential': credential, 'expires_in': expires}
    if refresh_token:
        result['refresh_token'] = refresh_token
    return result


def exchange(service, code, verifier):
    return _token(
        service,
        {
            'code': _short(code, 2048),
            'redirect_uri': service['_redirect'],
            'code_verifier': verifier,
        },
    )


def refresh(service, refresh_token, expected_subject):
    _credential(refresh_token)
    result = _token(service, {'grant_type': 'refresh_token', 'refresh_token': refresh_token})
    _check(result['subject'] == expected_subject and result.get('refresh_token'), 'expired')
    return result


def _repositories(credential):
    """只遍历当前 App 与本人的安装交集，分页合并多个安装，限制串行请求总量和时间。"""
    deadline = time.monotonic() + 20
    remaining = MAX_DISCOVERY_REQUESTS

    def pages(path, field):
        nonlocal remaining
        for page in range(1, MAX_DISCOVERY_REQUESTS + 1):
            _check(remaining > 0, 'unavailable')
            remaining -= 1
            result, _ = _get(
                credential,
                path,
                params={'page': page, 'per_page': 100},
                deadline=deadline,
            )
            rows, total = result.get(field), result.get('total_count')
            _check(isinstance(rows, list) and len(rows) <= 100 and type(total) is int and total >= 0)
            for row in rows:
                _check(isinstance(row, dict))
                yield row
            if page * 100 >= total:
                return
            _check(rows, 'unavailable')
        raise AdapterError('unavailable')

    seen = set()
    for installation in pages('/user/installations', 'installations'):
        if installation.get('suspended_at'):
            continue
        permissions = installation.get('permissions')
        if not isinstance(permissions, dict) or permissions.get('pull_requests') not in ('read', 'write'):
            continue
        install_id = _numeric_id(installation.get('id'))
        for repo in pages(f'/user/installations/{install_id}/repositories', 'repositories'):
            ident = _numeric_id(repo.get('id'))
            name = repo.get('full_name')
            _check(isinstance(name, str) and REPO_NAME.fullmatch(name) and credential not in name)
            if ident not in seen and not repo.get('disabled'):
                seen.add(ident)
                yield {'id': ident, 'name': name}


def resources(credential, *, page=1):
    _check(type(page) is int and 1 <= page <= MAX_PAGES)
    start = (page - 1) * REPO_PAGE_SIZE
    items = list(islice(_repositories(credential), start, start + REPO_PAGE_SIZE + 1))
    return {'items': items[:REPO_PAGE_SIZE], 'has_more': len(items) > REPO_PAGE_SIZE}


def verify_repository(credential, resource_id: str):
    _check(isinstance(resource_id, str) and REPO_ID.fullmatch(resource_id))
    for repo in _repositories(credential):
        if repo['id'] == resource_id:
            return repo
    raise AdapterError('denied')


def _pulls_path(repo):
    _check(isinstance(repo, dict))
    ident, name = repo.get('id'), repo.get('name')
    _check(isinstance(ident, str) and REPO_ID.fullmatch(ident))
    _check(isinstance(name, str) and REPO_NAME.fullmatch(name))
    return f'/repos/{name}/pulls'


def _project(credential, repo, pr, *, expected_number=None):
    _check(isinstance(pr, dict))
    base = pr.get('base')
    _check(isinstance(base, dict) and isinstance(base.get('repo'), dict))
    # 在权限检查和读取之间仓库可能更名或被同名仓库替代。
    _check(_numeric_id(base['repo'].get('id')) == repo['id'], 'denied')
    number = pr.get('number')
    _numeric_id(number)
    if expected_number is not None:
        _check(number == expected_number, 'denied')
        _check(pr.get('state') != 'closed', 'closed')
    _check(pr.get('state') == 'open', 'denied')
    updated_at = pr.get('updated_at')
    _check(isinstance(updated_at, str) and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', updated_at))
    try:
        datetime.fromisoformat(updated_at)
    except ValueError:
        raise AdapterError('invalid') from None
    user = pr.get('user')
    _check(user is None or isinstance(user, dict))
    result = {
        'number': number,
        'title': _short(pr.get('title'), 1024),
        'author': _short(user.get('login'), 100) if user is not None else None,
        'updated_at': updated_at,
        'url': f'https://github.com/{repo["name"]}/pull/{number}',
    }
    _check(all(credential not in value for value in result.values() if isinstance(value, str)))
    return result


def list_open_prs(credential, repo, *, page=1):
    _check(type(page) is int and 1 <= page <= MAX_PAGES)
    rows, links = _get(
        credential,
        _pulls_path(repo),
        params={
            'state': 'open',
            'sort': 'updated',
            'direction': 'desc',
            'page': page,
            'per_page': PR_PAGE_SIZE,
        },
        expect_list=True,
    )
    _check(isinstance(rows, list) and len(rows) <= PR_PAGE_SIZE)
    items = [_project(credential, repo, row) for row in rows]
    _check(len({p['number'] for p in items}) == len(items))
    items.sort(key=lambda p: (p['updated_at'], p['number']), reverse=True)
    return {'items': items, 'has_more': bool(re.search(r';\s*rel="next"', links or ''))}


def get_pr_summary(credential, repo, *, number):
    _numeric_id(number)
    raw, _ = _get(credential, f'{_pulls_path(repo)}/{number}')
    result = _project(credential, repo, raw, expected_number=number)
    for key in ('additions', 'deletions', 'changed_files'):
        value = raw.get(key)
        _check(type(value) is int and 0 <= value < 2**63)
        result[key] = value
    return result
