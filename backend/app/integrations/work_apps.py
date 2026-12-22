"""受控的外部工作服务。只接受部署方配置的固定端点，不执行服务下发的命令。"""

import base64
import hashlib
import ipaddress
import json
import os
import re
import socket
import time
from urllib.parse import urlencode, urlsplit

import httpx

FEISHU = 'https://open.feishu.cn/open-apis'
DESKTOP_CALLBACK = 'https://haigong.localhost:18443/integrations/callback'
AUTHORIZE = 'https://accounts.feishu.cn/open-apis/authen/v1/authorize'
DOC_SCOPE = 'docx:document:readonly'
PROTOCOL = '2025-11-25'
MAX_TEXT = 16_000
MAX_BYTES = 2 * 1024 * 1024
KEY = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}')
IDENTIFIER = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}')
DOMAIN = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}')
PATH = re.compile(r'(?:/[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,99})+')
MESSAGES = {
    'closed': '此 PR 已关闭，请按最新状态核对',
    'invalid': '服务配置、输入或响应格式不符合要求',
    'denied': '当前账号没有此操作或资料的访问权限',
    'expired': '连接授权已失效，请重新连接',
    'unavailable': '服务暂时不可用，请稍后重试',
    'unknown': '未获得确定回执，请先在目标系统核对结果，切勿重复提交',
}


class AdapterError(Exception):
    """只向上层传递固定错误，不携带请求地址、凭据或服务响应。"""

    def __init__(self, code: str):
        self.code = code
        super().__init__(MESSAGES[code])


def _check(condition, code='invalid'):
    if not condition:
        raise AdapterError(code)


def _short(value, limit):
    _check(isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and value.strip())
    return value.strip()


def _credential(value):
    _check(isinstance(value, str) and re.fullmatch(r'[\x21-\x7e]{1,8192}', value))


def _url(value):
    from app.integrations import feishu

    _check(
        isinstance(value, str)
        and len(value) <= 1024
        and re.fullmatch(r'https://[a-z0-9.-]+(?:/[A-Za-z0-9./_@!:=+-]*)?', value)
    )
    parts = urlsplit(value)
    _check(len(parts.netloc) <= 253 and DOMAIN.fullmatch(parts.netloc))
    _check(
        not parts.path or PATH.fullmatch(parts.path)
        or (parts.netloc == 'open.feishu.cn' and feishu.API_PATHS.fullmatch(parts.path))
        or (
            parts.netloc == 'api.github.com'
            and re.fullmatch(r'/repos/[a-zA-Z0-9_-]{1,100}/(?!\.{1,2}/)\.[a-zA-Z0-9._-]{1,99}/pulls(?:/[1-9][0-9]*)?', parts.path)
        )
    )
    return parts


def _configured(item):
    _check(isinstance(item, dict) and item.keys() == {'id', 'name', 'description', 'kind', 'endpoint', 'actions'})
    kind = item['kind']
    _check(kind in ('openapi', 'mcp') and KEY.fullmatch(_short(item['id'], 40)) and item['id'].lower() != 'feishu')
    _check(item['id'] == item['id'].strip())
    _url(item['endpoint'])
    _short(item['name'], 80)
    _short(item['description'], 500)
    _check(isinstance(item['actions'], list) and 1 <= len(item['actions']) <= 32)
    allowed, bindings = [], {}
    for action in item['actions']:
        field = 'path' if kind == 'openapi' else 'tool'
        _check(isinstance(action, dict) and action.keys() == {'key', 'name', 'effect', 'audience', field})
        key, effect, binding = action['key'], action['effect'], _short(action[field], 256)
        _check(KEY.fullmatch(_short(key, 40)) and key == key.strip() and key not in bindings)
        _check(effect in ('read', 'create', 'send') and binding not in bindings.values())
        _short(action['name'], 100)
        _short(action['audience'], 200)
        if kind == 'openapi':
            _check(PATH.fullmatch(binding) and binding != '/me')
        else:
            _check(IDENTIFIER.fullmatch(binding))
        bindings[key] = binding
        allowed.append({k: action[k] for k in ('key', 'name', 'effect', 'audience')})
    return {**item, 'actions': allowed, '_bindings': bindings}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _check(key not in result)
        result[key] = value
    return result


def _json(value):
    try:
        data = json.loads(value, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise AdapterError('invalid') from None
    return data


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def services(*, issues: list[str] | None = None) -> dict[str, dict]:
    """部署配置与个人授权分离。忽略不合规的服务，不将私密信息放入服务描述。"""
    result = {}
    raw = os.environ.get('HAIGONG_WORK_APPS', '[]')
    try:
        _check(len(raw) <= 128_000)
        items = _json(raw or '[]')
        _check(isinstance(items, list) and len(items) <= 64)
        for definition in items:
            item = _configured(definition)
            # 旧的自定义同名项不能冒用内置 GitHub 的身份或导致其他服务失效。
            if item['id'].lower() == 'github':
                if issues is not None:
                    issues.append('GitHub 为保留标识，已忽略同名自定义服务。请为该服务分配独立标识。')
                continue
            _check(item['id'] not in result)
            result[item['id']] = item
    except AdapterError:
        # 重名或无效条目可能导致同一标识绑定到错误的系统，整组关闭。
        result.clear()
        if issues is not None:
            issues.append('自定义服务清单无效，本组服务已停用。请检查格式、大小及重复标识。')
    for item in result.values():
        item['revision'] = _digest(json.dumps(item, sort_keys=True, separators=(',', ':')))
    from app.integrations import feishu_auth, github

    if provider := feishu_auth.configured():
        result['feishu'] = provider
    if provider := github.configured():
        result['github'] = provider
    if issues is not None:
        for key, name in (('github', 'GitHub'), ('feishu', '飞书')):
            if key in result:
                continue
            if key == 'feishu' and os.environ.get('HAIGONG_FEISHU_MODE') == 'cli':
                issues.append('请核对飞书 CLI 技能包和命令清单是否完整，并确认未混用组织自建应用配置。')
                continue
            if key == 'feishu' and os.environ.get('HAIGONG_FEISHU_MODE', 'oauth') != 'oauth':
                issues.append('请核对飞书授权模式。个人应用模式不能混用组织自建应用配置。')
                continue
            required = ('CLIENT_ID', 'CLIENT_SECRET', 'REDIRECT_URI')
            configured = sum(bool(os.environ.get(f'HAIGONG_{key.upper()}_{suffix}')) for suffix in required)
            if not configured:
                issues.append(f'{name} 尚未配置。')
            elif configured < len(required):
                issues.append(f'{name} 配置不完整，请检查应用标识、密钥和回调地址是否均已注入。')
            else:
                issues.append(f'{name} 配置格式无效，请检查应用标识、密钥和 HTTPS 回调地址。')
    return result


def validate_target(target: str) -> str:
    _check(isinstance(target, str) and IDENTIFIER.fullmatch(target))
    return target


def normalize_resource(service: dict, resource: str, action='read_document') -> str:
    if service.get('auth_mode') == 'cli' and action.startswith('lark-'):
        _check(isinstance(resource, str) and len(resource) <= 500)
        return resource.strip()
    if service['kind'] != 'feishu':
        return validate_target(resource)
    from app.integrations import feishu

    return feishu.normalize_resource(action, resource)


def _public_ip(host):
    # 解析一次，实际 TCP 连接使用已检查的 IP，TLS 和 Host 仍校验原域名。
    answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    _check(answers, 'unavailable')
    for answer in answers:
        address = ipaddress.ip_address(answer[4][0])
        _check(address.is_global and not address.is_multicast and not address.is_reserved, 'denied')
        if isinstance(address, ipaddress.IPv6Address):
            _check(
                not (
                    address.ipv4_mapped
                    or address.sixtofour
                    or address.teredo
                    or address in ipaddress.ip_network('64:ff9b::/96')
                ),
                'denied',
            )
    return answers[0][4][0]


def _chunks(response, deadline):
    _check(response.headers.get('content-encoding', 'identity').lower() == 'identity')
    size = 0
    for chunk in response.iter_raw():
        size += len(chunk)
        _check(size <= MAX_BYTES)
        _check(time.monotonic() < deadline, 'unavailable')
        yield chunk


def _payload(response, deadline, rpc_id, expect_list=False):
    chunks = _chunks(response, deadline)
    content_type = response.headers.get('content-type', '').partition(';')[0].strip().lower()
    if content_type == 'text/event-stream' and rpc_id is not None:
        # 在 JSON-RPC 应答后立即结束，不等待长连接关闭，也不接受服务端发起的调用。
        pending = bytearray()
        for chunk in chunks:
            pending.extend(chunk)
            while boundary := re.search(rb'\r?\n\r?\n', pending):
                event = pending[: boundary.start()]
                del pending[: boundary.end()]
                data = b'\n'.join(line[5:].lstrip() for line in event.splitlines() if line.startswith(b'data:'))
                if data:
                    message = _json(data)
                    _check(isinstance(message, dict))
                    if message.get('id') == rpc_id:
                        return message
        raise AdapterError('unavailable')
    _check(content_type == 'application/json' or content_type.endswith('+json'))
    result = _json(b''.join(chunks))
    _check(isinstance(result, list if expect_list else dict))
    return result


def _request(
    url, *, body=None, credential=None, headers=None, rpc_id=None, notification=False, oauth=False,
    params=None, form=False, expect_list=False, response_header='Mcp-Session-Id', deadline=None, device_poll=False,
):
    parts = _url(url)
    outgoing = {
        'Host': parts.netloc,
        'Accept': 'application/json',
        'Accept-Encoding': 'identity',
        **(headers or {}),
    }
    if credential is not None:
        _credential(credential)
        outgoing['Authorization'] = 'Bearer ' + credential
    try:
        if deadline is None:
            deadline = time.monotonic() + 20
        pinned = httpx.URL(url).copy_with(host=_public_ip(parts.netloc))
        remaining = deadline - time.monotonic()
        _check(remaining > 0, 'unavailable')
        request = httpx.Request(
            'POST' if body is not None else 'GET',
            pinned,
            headers=outgoing,
            params=params,
            data=body if form else None,
            json=None if form else body,
            extensions={
                'sni_hostname': parts.netloc,
                'timeout': httpx.Timeout(min(12, remaining), connect=min(5, remaining)).as_dict(),
            },
        )
        # 直接使用 HTTPTransport，避免客户端访问日志记录路径，不跟随重定向或环境代理。
        with httpx.HTTPTransport(trust_env=False, retries=0) as transport:
            response = transport.handle_request(request)
            try:
                status = response.status_code
                if device_poll and status == 400:
                    # RFC 8628 returns authorization_pending and slow_down as HTTP 400.
                    reply = _payload(response, deadline, None)
                    _check(reply.get('error') in (
                        'authorization_pending', 'slow_down', 'access_denied', 'expired_token', 'invalid_grant'
                    ), 'denied')
                    return reply, None
                if status == 401 or (oauth and status == 400):
                    raise AdapterError('expired')
                if status == 403 and (
                    response.headers.get('x-ratelimit-remaining') == '0' or 'retry-after' in response.headers
                ):
                    raise AdapterError('unavailable')
                if status in (403, 404):
                    raise AdapterError('denied')
                _check(status not in (408, 429) and status < 500, 'unavailable')
                if notification:
                    _check(status == 202)
                    return {}, None
                _check(status in (200, 201))
                return _payload(response, deadline, rpc_id, expect_list), response.headers.get(response_header)
            finally:
                response.close()
    except (OSError, httpx.HTTPError, httpx.StreamError, ValueError, TypeError):
        raise AdapterError('unavailable') from None


def check_callback(redirect):
    # This exception is only for the browser callback, never a server-side request.
    if redirect == DESKTOP_CALLBACK:
        _check(os.environ.get('ENVIRONMENT') == 'desktop')
    else:
        _check(_url(redirect).path == '/integrations/callback')


def authorize(service: dict, state: str, verifier: str, *, actions=('read_document',)) -> str:
    _check(service['kind'] in ('feishu', 'github') and re.fullmatch(r'[a-zA-Z0-9._~-]{43,128}', verifier))
    _check(re.fullmatch(r'[a-zA-Z0-9._~-]{16,256}', state))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    if service['kind'] == 'github':
        from app.integrations import github

        return github.authorize(service, state, challenge)
    from app.integrations import feishu_auth

    _check(service['auth_mode'] == 'oauth')
    return (
        AUTHORIZE
        + '?'
        + urlencode(
            {
                'client_id': service['_client'],
                'redirect_uri': service['_redirect'],
                'response_type': 'code',
                'scope': feishu_auth.scopes(actions),
                'state': state,
                'code_challenge': challenge,
                'code_challenge_method': 'S256',
            }
        )
    )


def _identity(subject, label):
    return {'subject': _digest(_short(subject, 256)), 'account_label': _short(label, 80)}


def exchange(service: dict, code: str, verifier: str, *, actions=('read_document',)) -> dict:
    _check(service['kind'] in ('feishu', 'github') and re.fullmatch(r'[a-zA-Z0-9._~-]{43,128}', verifier))
    if service['kind'] == 'github':
        from app.integrations import github

        return github.exchange(service, code, verifier)
    from app.integrations import feishu_auth

    _check(service['auth_mode'] == 'oauth')
    secret = os.environ.get('HAIGONG_FEISHU_CLIENT_SECRET')
    _check(secret and _short(code, 2048))
    reply, _ = _request(
        FEISHU + '/authen/v2/oauth/token',
        oauth=True,
        body={
            'grant_type': 'authorization_code',
            'client_id': service['_client'],
            'client_secret': secret,
            'redirect_uri': service['_redirect'],
            'code': code,
            'code_verifier': verifier,
            'scope': feishu_auth.scopes(actions),
        },
    )
    return feishu_auth.user_identity(reply, actions, secret=secret)


def _rpc(service, credential, method, params, ident, session=None):
    headers = {'Accept': 'application/json, text/event-stream'}
    if session:
        _check(re.fullmatch(r'[\x21-\x7e]{1,256}', session))
        headers['Mcp-Session-Id'] = session
    if method != 'initialize':
        headers['MCP-Protocol-Version'] = PROTOCOL
    body = {'jsonrpc': '2.0', 'method': method, 'params': params}
    if ident is not None:
        body['id'] = ident
    reply, sid = _request(
        service['endpoint'],
        credential=credential,
        body=body,
        headers=headers,
        rpc_id=ident,
        notification=ident is None,
    )
    if ident is None:
        return
    _check(reply.get('jsonrpc') == '2.0' and reply.get('id') == ident and 'error' not in reply)
    _check(isinstance(reply.get('result'), dict))
    return reply['result'], sid


def _schema(tool, action):
    spec = tool.get('inputSchema')
    fields = {'resource'} if action['effect'] == 'read' else {'target', 'content', 'request_id'}
    _check(isinstance(spec, dict) and spec.get('type') == 'object' and isinstance(spec.get('properties'), dict))
    _check(set(spec['properties']) == fields and isinstance(spec.get('required'), list))
    _check(len(spec['required']) == len(fields) and all(name in spec['required'] for name in fields))
    for prop in spec['properties'].values():
        _check(isinstance(prop, dict) and prop.get('type') == 'string')
    annotations = tool.get('annotations', {})
    _check(isinstance(annotations, dict))
    if action['effect'] == 'read':
        _check(annotations.get('readOnlyHint', True) is True and not annotations.get('destructiveHint'), 'denied')


def _session(service, credential, selected=None):
    # 固定协议版本和已审动作。只检查清单，不注册远端新动作，也不读取远端说明作为指令。
    init, sid = _rpc(
        service,
        credential,
        'initialize',
        {'protocolVersion': PROTOCOL, 'capabilities': {}, 'clientInfo': {'name': 'haigong', 'version': '1.0'}},
        1,
    )
    _check(
        init.get('protocolVersion') == PROTOCOL
        and isinstance(init.get('capabilities'), dict)
        and isinstance(init['capabilities'].get('tools'), dict)
    )
    _rpc(service, credential, 'notifications/initialized', {}, None, sid)
    listing, _ = _rpc(service, credential, 'tools/list', {}, 2, sid)
    _check(
        isinstance(listing.get('tools'), list) and len(listing['tools']) <= 256 and not listing.get('nextCursor')
    )
    matched = False
    for action in service['actions']:
        if selected is not None and action['key'] != selected:
            continue
        name = service['_bindings'][action['key']]
        found = [t for t in listing['tools'] if isinstance(t, dict) and t.get('name') == name]
        if not found:
            continue
        _check(len(found) == 1, 'denied')
        _schema(found[0], action)
        matched = True
    _check(matched, 'denied')
    return sid


def _call(service, credential, tool, arguments, sid):
    result, _ = _rpc(service, credential, 'tools/call', {'name': tool, 'arguments': arguments}, 3, sid)
    _check(not result.get('isError'), 'denied')
    if isinstance(result.get('structuredContent'), dict):
        return result['structuredContent']
    content = result.get('content')
    _check(isinstance(content, list) and content)
    _check(
        all(isinstance(c, dict) and c.get('type') == 'text' and isinstance(c.get('text'), str) for c in content)
    )
    return {'text': '\n'.join(c['text'] for c in content)}


def connect(service: dict, credential: str) -> dict:
    _credential(credential)
    if service['kind'] == 'mcp':
        _session(service, credential)
        # MCP 没有统一身份接口。只按本次校验通过的授权区分主体，不披露摘要。
        return {'subject': _digest(credential), 'account_label': '个人 MCP 授权'}
    _check(service['kind'] == 'openapi')
    profile, _ = _request(service['endpoint'] + '/me', credential=credential)
    actions = profile.get('actions')
    # 只读账号无需申请该服务的写入权限；上游仍须对每个具体操作校验主体和资源。
    _check(isinstance(actions, list) and any(key in actions for key in service['_bindings']), 'denied')
    identity = _identity(profile.get('subject'), profile.get('account_label'))
    _check(credential not in identity['account_label'])
    return identity


def _binding(service, action_key, effects):
    _check(any(a['key'] == action_key and a['effect'] in effects for a in service['actions']), 'denied')
    return service.get('_bindings', {}).get(action_key)


def _cli_user(credential, action_key, expected_subject):
    from app.integrations import feishu, lark_runtime

    _check(lark_runtime.is_profile(credential), 'expired')
    user = lark_runtime.status(credential)
    _check(user['subject'] == expected_subject, 'expired')
    _check(set(feishu.SCOPES[action_key]).issubset(user['granted_scopes']), 'denied')


def read(service: dict, credential: str, action_key: str, resource: str, *, expected_subject=None) -> dict:
    _credential(credential)
    binding = _binding(service, action_key, ('read',))
    resource = normalize_resource(service, resource, action_key)
    if service['kind'] == 'feishu':
        from app.integrations import feishu

        if service.get('auth_mode') == 'cli':
            from app.integrations import lark_runtime, lark_tools
            _check(lark_runtime.is_profile(credential), 'expired')
            if action_key.startswith('lark-'):
                return lark_tools.preview(action_key, resource)
            _cli_user(credential, action_key, expected_subject)
        reply = feishu.read(credential, action_key, resource)
        source = reply['source']
    elif service['kind'] == 'mcp':
        reply = _call(
            service, credential, binding, {'resource': resource}, _session(service, credential, action_key)
        )
        source = service['name'] + ' · ' + resource
    else:
        _check(service['kind'] == 'openapi')
        source = service['endpoint'] + binding + '/' + resource
        reply, _ = _request(source, credential=credential)
    title, text = reply.get('title', resource), reply.get('text')
    _check(isinstance(title, str) and isinstance(text, str) and text.strip())
    _check(credential and all(credential not in field for field in (title, text, source)))
    _check(not re.search(r'[\x00\ud800-\udfff]', title + text))
    return {
        'title': title[:200],
        'text': text[:MAX_TEXT],
        'source': source,
        'truncated': len(text) > MAX_TEXT or bool(reply.get('truncated')),
    }


def write(service: dict, credential: str, action_key: str, target: str, content: str, request_id: str,
          *, expected_subject=None) -> dict:
    _credential(credential)
    binding = _binding(service, action_key, ('create', 'send'))
    _check(service['kind'] in ('mcp', 'openapi', 'feishu'))
    request_id = validate_target(request_id)
    _check(isinstance(content, str) and content.strip() and len(content) <= MAX_TEXT and '\x00' not in content)
    _check(isinstance(target, str) and credential not in content and credential not in target)
    if service['kind'] == 'feishu':
        from app.integrations import feishu

        if service.get('auth_mode') == 'cli':
            _cli_user(credential, action_key, expected_subject)
        return feishu.write(credential, action_key, target, content, request_id,
                            expected_subject=expected_subject)
    target = validate_target(target)
    args = {'target': target, 'content': content, 'request_id': request_id}
    sid = _session(service, credential, action_key) if service['kind'] == 'mcp' else None
    try:
        if service['kind'] == 'mcp':
            reply = _call(service, credential, binding, args, sid)
        else:
            reply, _ = _request(
                service['endpoint'] + binding,
                credential=credential,
                body=args,
                headers={'Idempotency-Key': request_id},
            )
        receipt = validate_target(reply.get('receipt'))
        _check(reply.get('request_id') == request_id and credential not in receipt and not reply.get('error'))
        _check(reply.get('ok', True) is True and reply.get('success', True) is True)
        _check(reply.get('status', 'done') in ('done', 'completed', 'success', 'created', 'sent'))
        return {'receipt': receipt}
    except AdapterError:
        # 尝试写操作后任何不确定结果都需要人工核对，不自动重试。
        raise AdapterError('unknown') from None
