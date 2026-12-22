"""WorkBuddy-style skill routing. Never pass model-authored shell strings to the host."""

import hashlib
import json
import re
from functools import cache
from pathlib import Path

from app.integrations import lark_catalog
from app.integrations.work_apps import AdapterError, _check

INDEX_HASH = '119f550876c54afa0a11f0f5fa8f73b38d25a0b8c48c4b2687d865fb9a41f3a1'
ALIASES = {'lark-note', 'lark-vc', 'lark-vc-agent', 'lark-minutes'}
MEETING = {'vc', 'note', 'minutes'}
WORKFLOWS = {
    'lark-workflow-standup-report': {'calendar', 'task'},
    'lark-workflow-meeting-summary': MEETING | {'docs', 'drive', 'calendar'},
}
WORKFLOW_COMMANDS = {
    'lark-workflow-standup-report': {'calendar +agenda', 'task +get-my-tasks'},
    'lark-workflow-meeting-summary': {
        'vc +search',
        'vc +detail',
        'note +detail',
        'minutes +detail',
        'drive metas batch_query',
        'docs +fetch',
        'docs +create',
        'docs +update',
    },
}
META = {'lark-shared', 'lark-openapi-explorer', 'lark-skill-maker'}
# These commands can operate on local files, start persistent processes or expose
# secrets. A skill is a manual, not permission to run its shell examples.
UNSAFE = re.compile(
    r'(?:^|[ +_.-])(?:download|upload|import|export|script|watch|sync|pull|push|screenshot|'
    r'credential|password|secret|webhook|daemon|media|key|automation|token|subscribe|unsubscribe|'
    r'preview|env|csv-put|lint-html|recovery|db-execute|raw|debug|local)(?:$|[ ._-])'
)
SENSITIVE = re.compile(
    r'(?i)(?:access_token|refresh_token|tenant_access_token|app_secret|authorization|password|'
    r'client_secret|device_code|private_key|app_access_token|api_key|session_key|cookie|signed_url|'
    r'download_url|webhook_url|temporary_download_url)'
)
UNSAFE_VALUE = re.compile(
    r'(?i)(?:[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]|!\[.*?\]\(|<\s*(?:img|image|video|audio|iframe)\b|'
    r'file://|(?:^|[/\\])\.\.[/\\]|(?:https?://)[^/\s]+@|bearer\s+\S+|(?:^|\W)lark_[a-f0-9]{32}\b)'
)
LIMIT = 6000


def revision():
    return INDEX_HASH


@cache
def commands():
    raw = Path(__file__).with_name('lark_commands.json').read_bytes().replace(b'\r\n', b'\n')
    _check(hashlib.sha256(raw).hexdigest() == INDEX_HASH, 'unavailable')
    return json.loads(raw)


def domains(key):
    if key in META:
        return set()
    if key in WORKFLOWS:
        return WORKFLOWS[key]
    if key == 'lark-meeting':
        return MEETING
    if key == 'lark-vc-agent':
        return {'vc'}
    if key in {s['key'] for s in lark_catalog.skills()}:
        return {'docs' if key == 'lark-doc' else key.removeprefix('lark-')}
    return set()


def scope(key, approved):
    _check(key in approved and key in {s['key'] for s in lark_catalog.skills()}, 'denied')
    if key == 'lark-shared':
        return set().union(*(domains(k) for k in approved if k.startswith('lark-')))
    return domains(key)


def permits(key, args):
    """A workflow grants only the commands it orchestrates, not whole domains."""
    if key in WORKFLOW_COMMANDS:
        return any(args[: len(head.split())] == head.split() for head in WORKFLOW_COMMANDS[key])
    return args[0] in domains(key)


def preview(key, resource):
    item = next((s for s in lark_catalog.skills() if s['key'] == key), None)
    _check(item, 'denied')
    usage = '自动选择本次可用的飞书技能' if key == 'lark-shared' else item['title']
    text = f'{usage}\n{item["description"]}\n'
    if resource:
        text += f'本次需求：{resource}\n'
    text += '任务将加载官方技能说明。每条业务命令会展示账号与参数，确认后才访问飞书，返回内容将交给本次模型。'
    return {
        'title': usage,
        'source': f'飞书官方 CLI · {key}',
        'text': text,
        'truncated': False,
    }


def _business_allowed(name):
    if name.startswith('apps '):
        return name in {
            'apps +get',
            'apps +list',
            'apps +analytics-list',
            'apps +features',
            'apps +member-list',
            'apps +release-list',
            'apps +role-list',
        }
    return not UNSAFE.search(name) and name not in {
        'drive +status',
        'drive +inspect',
        'drive +cover',
    }


def reference(key, path, offset, *, transform=None):
    try:
        content = lark_catalog.read(key, path)
    except ValueError:
        raise AdapterError('invalid') from None
    if transform is not None:
        content = transform(content)
    _check(type(offset) is int and 0 <= offset < len(content))
    end = min(len(content), offset + LIMIT)
    return {
        'key': key,
        'path': path,
        'content': content[offset:end],
        'offset': offset,
        'next_offset': end if end < len(content) else None,
        'total_characters': len(content),
    }


def _check_value(value):
    _check(value and not value.lstrip().startswith(('@', '-')) and not UNSAFE_VALUE.search(value))
    _check(not SENSITIVE.search(value))
    _check(not re.search(r'(?i)(?:^|[\s"\x27])(?:[a-z]:[\\/]|/[^/\s]|\\\\)', value))


def command(argv, allowed, *, explorer=False):
    """Derive the actual command and effect independently of the model and UI."""
    _check(type(argv) is list and 2 <= len(argv) <= 64 and all(isinstance(v, str) and v for v in argv))
    _check(sum(map(len, argv)) <= 12000)
    index = commands()
    if argv[0] == 'schema':
        _check(len(argv) == 2 and re.fullmatch(r'[a-z][a-z0-9_.]{2,128}', argv[1]))
        _check(
            (explorer or argv[1].split('.')[0] in allowed)
            and any(k.replace(' ', '.') == argv[1] for k in index)
        )
        return 'schema', argv
    _check(argv[0] in allowed or (explorer and argv[-1] == '--help'), 'denied')
    if argv[0] == 'event':
        _check(
            argv == ['event', 'list']
            or (len(argv) == 3 and argv[1] == 'schema' and re.fullmatch(r'[a-z0-9_.]{1,128}', argv[2]))
        )
        return 'schema', [*argv, '--json']
    if argv[-1] == '--help':
        prefix = ' '.join(argv[:-1])
        _check(any((k + ' ').startswith(prefix + ' ') for k in index))
        return 'help', [prefix]
    n = 2 if argv[1].startswith('+') else 3
    head = ' '.join(argv[:n])
    _check(len(argv) >= n and head in index and head.split(' ') == argv[:n] and _business_allowed(head))
    risk, values, switches = index[head]
    i, seen = n, set()
    while i < len(argv):
        flag = argv[i]
        _check(flag.startswith('--') and flag not in seen)
        seen.add(flag)
        i += 1
        if flag[2:] in switches:
            continue
        _check(flag[2:] in values and i < len(argv))
        value = argv[i]
        _check_value(value)
        if flag in ('--params', '--data', '--json'):
            try:
                obj = json.loads(value, parse_constant=lambda _: _check(False))
                _check(isinstance(obj, (dict, list)))
                _check_value(json.dumps(obj, ensure_ascii=False))
            except (ValueError, RecursionError):
                raise AdapterError('invalid') from None
        if flag in ('--url', '--doc', '--link') and '://' in value:
            _check(
                re.fullmatch(
                    r'https://[a-zA-Z0-9.-]+\.(?:feishu\.cn|larksuite\.com)/[^\s]+',
                    value,
                )
            )
        i += 1
    # The one-shot approval gate in execution_policy binds the full argv before
    # the execution layer may add --yes for a high-risk action.
    _check(risk in {'read', 'write', 'high-risk-write'})
    return risk, [*argv, '--as', 'user']


def business_heads(key, approved):
    """说明、帮助及输入纠正共用当前可用的命令。组合工作流只提供自己的命令。"""
    skills = approved if key == 'lark-shared' else (key,)
    domains_allowed, exact = set(), set()
    for skill in skills:
        if skill in WORKFLOW_COMMANDS:
            exact.update(WORKFLOW_COMMANDS[skill])
        elif skill.startswith('lark-'):
            domains_allowed.update(domains(skill))
    return {name for name in commands() if _business_allowed(name)
            and (name in exact or name.split(' ', 1)[0] in domains_allowed)}


def help_index(prefix, *, heads=None):
    return {
        key: {'risk': risk, 'value_flags': flags, 'switches': switches}
        for key, (risk, flags, switches) in commands().items()
        if (key + ' ').startswith(prefix + ' ') and _business_allowed(key) and (heads is None or key in heads)
    }


def safe_result(data, profile):
    """Remove credential-shaped fields before results enter task history or the model."""

    def clean(value):
        if isinstance(value, dict):
            return {
                k: clean(v)
                for k, v in value.items()
                if not SENSITIVE.search(k) and k not in {'_notice', 'token', 'headers', 'request'}
            }
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, str) and (
            profile in value
            or SENSITIVE.search(value)
            or re.search(
                r'(?i)bearer\s+\S+|[?&](?:signature|access_token|x-amz-signature)=',
                value,
            )
        ):
            return '[已隐藏授权信息]'
        return value

    body = json.dumps(clean(data), ensure_ascii=False, allow_nan=False)
    _check(profile not in body and not re.search(r'[\ud800-\udfff]', body))
    return {'content': body[:LIMIT], 'truncated': len(body) > LIMIT}
