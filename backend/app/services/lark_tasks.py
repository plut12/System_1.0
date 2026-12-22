"""Feishu task tools share the existing per-user source grant and task approval ledger."""

from uuid import UUID

from app.core.db import SessionFactory
from app.integrations import (
    feishu,
    lark_catalog,
    lark_guidance,
    lark_runtime,
    lark_tools,
    work_apps,
)
from app.integrations.models import ModelCallError
from app.models.integrations import IntegrationOperation
from app.services import integration_access as access
from app.services import lark_search

TOOLS = {'lark_cli', 'lark_reference', 'web_search'}


def requires_confirmation(run, action):
    return action.name == 'lark_cli' or (action.name == 'web_search' and bool(run.request.get('_lark_skill')))


def is_message(action):
    return (action.name == 'lark_cli' and action.arguments.get('_risk') in ('write', 'high-risk-write')
            and action.arguments.get('argv', [])[:2] in (['im', '+messages-send'], ['im', '+messages-reply']))


def send_grant_needed(db, run, action):
    """Project the current login, including checkpoints saved before send-scope checks existed."""
    if not is_message(action):
        return None
    account = access.account_row(db, run.org_id, run.owner_id, 'feishu')
    missing = feishu.missing_send_scopes(access.unseal(account))
    if missing:
        return {'connection_id': str(account.binding), 'scopes': missing}
    return None


def recheck_sender(db, run, row):
    """If permission was lost after approval, invalidate that approval before dispatch."""
    account = access.account_row(db, run.org_id, run.owner_id, 'feishu')
    saved = access.unseal(account)
    try:
        current = lark_runtime.status(saved['credential'])
    except work_apps.AdapterError as error:
        if error.code == 'expired':
            raise ModelCallError('INTEGRATION_REVOKED', '飞书登录已失效') from None
        raise ModelCallError('INTEGRATION_CHECK_FAILED', '暂时无法核对飞书账号') from None
    if current['subject'] != saved['subject']:
        raise ModelCallError('INTEGRATION_REVOKED', '飞书账号已变更')
    if not (feishu.missing_send_scopes(saved) or feishu.missing_send_scopes(current)):
        return
    # A local status check can narrow cached permissions, never add any.
    db.refresh(account, with_for_update=True)
    if not account.ciphertext or access.unseal(account) != saved:
        raise ModelCallError('INTEGRATION_REVOKED', '飞书账号已变更')
    retained = set(saved.get('granted_scopes', [])) & set(current.get('granted_scopes', []))
    access.seal(account, {**saved, 'granted_scopes': sorted(retained)})
    run.state = {**run.state, '_permission_grants': [
        grant for grant in run.state.get('_permission_grants', []) if grant.get('action_id') != str(row.id)
    ]}
    run.state.pop('approved_action_id', None)


def approval_card(row):
    # 必须展示实际批准的规范参数，不能展示模型提交的别名或未生效的日期。
    return {
        'arguments': {k: v for k, v in row.arguments.items()
                      if not k.startswith('_') and k not in {'summary', 'task_id'}},
        'confirmation_digest': row.authorization['arguments_sha256'],
        'allowed_decisions': ['allow_once', 'deny'],
    }


def _tool(name, description, required, **properties):
    return {
        'name': name,
        'description': description,
        'parameters': {
            'type': 'object',
            'additionalProperties': False,
            'properties': properties,
            'required': required,
        },
    }


def _manual_keys(key, approved):
    keys = {key, 'lark-shared'}
    if key == 'lark-shared':
        keys.update(k for k in approved if k.startswith('lark-'))
    if keys & lark_tools.ALIASES:
        keys.add('lark-meeting')
    return keys


def capabilities(db, run, op):
    key = op.action
    policy = access.policy_row(db, run.org_id, 'feishu')
    source = access.unseal(op)
    domains = lark_tools.scope(key, policy.actions)
    heads = lark_tools.business_heads(key, policy.actions)
    catalog = lark_catalog.skills()
    cli = {
        'service': 'feishu',
        'skill': key,
        'goal': source['_resource'],
        'domains': sorted(domains),
        'identity': 'user',
        'manual': lark_guidance.reference(key, 'SKILL.md', 0, domains, heads),
        'shared': lark_guidance.instructions(domains) if key != 'lark-shared' else '',
    }
    if key == 'lark-shared':
        cli['available_skills'] = [s for s in catalog if s['key'] in policy.actions]
        goal = run.request['content'] + '\n' + source['_resource']
        hints = lark_guidance.suggested(policy.actions, goal)
        loaded = [k for k in run.state.get('_lark_loaded', []) if k in policy.actions]
        cli['loaded_skills'] = list(dict.fromkeys([*loaded, *hints[:3]]))
        cli['skill_guides'] = []
        for k in cli['loaded_skills'][:3]:
            doc = lark_guidance.reference(k, 'SKILL.md', 0, domains, heads)
            cli['skill_guides'].append({'key': k, 'content': doc['content'][:1000],
                                        'next_offset': 1000 if doc['total_characters'] > 1000 else None})
    if key in lark_tools.ALIASES:
        cli['meeting'] = lark_guidance.reference('lark-meeting', 'SKILL.md', 0, domains, heads)
    tools = [
        _tool(
            'lark_reference',
            '读取官方技能或参考文档。跨目录引用用对应的 key 和技能目录内的相对路径，按 next_offset 续读。',
            ['key', 'path'],
            key={'type': 'string', 'enum': sorted(_manual_keys(key, policy.actions))},
            path={'type': 'string', 'maxLength': 180},
            offset={'type': 'integer', 'minimum': 0},
        ),
        _tool(
            'lark_cli',
            '只传 argv 字符串数组，不含命令名、身份或 --yes。按 domains 选择业务命令。'
            '支持的参数见对应域 --help。真实业务命令先展示再执行。',
            ['argv'],
            argv={
                'type': 'array',
                'items': {'type': 'string'},
                'minItems': 2,
                'maxItems': 64,
            },
        ),
    ]
    if search := lark_search.tool(db, run):
        tools.append(search)
        cli['public_search'] = lark_search.guidance(run)
    return tools, {'content': run.request['content'], 'history': [], 'connector': cli}


def parse(db, run, name, values, allowed):
    op = access.validate(db, run, allowed)
    if (
        not op
        or op.service != 'feishu'
        or op.action != run.request.get('_lark_skill')
        or name not in TOOLS
        or run.state.get('closing')
    ):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '本轮仅可使用所选飞书技能')
    if name == 'web_search':
        return lark_search.parse(db, run, values), None, None
    policy = access.policy_row(db, run.org_id, 'feishu')
    domains = lark_tools.scope(op.action, policy.actions)
    heads = lark_tools.business_heads(op.action, policy.actions)
    argv = []
    try:
        if name == 'lark_reference':
            key = values.get('key')
            if (set(values) - {'key', 'path', 'offset'} or not isinstance(key, str)
                    or key not in _manual_keys(op.action, policy.actions)):
                lark_guidance.fail('请使用开放技能的 key、path 和可选的 offset，不可加载范围外的技能。')
            lark_guidance.reference(key, values.get('path', 'SKILL.md'), values.get('offset', 0), domains, heads)
            return values, None, None
        if set(values) != {'argv'}:
            lark_guidance.fail('lark_cli 的 arguments 只能包含 argv 数组，不能传 command、args 或命令字符串。')
        argv = lark_guidance.normalize(values['argv'], domains)
        risk, args = lark_tools.command(argv, domains, explorer=op.action in lark_tools.META)
        account = access.account_row(db, run.org_id, run.owner_id, 'feishu')
        saved = {'argv': argv, '_risk': risk, '_account_label': account.label}
        if risk in ('read', 'write', 'high-risk-write'):
            matched = lark_guidance.resolve(op.action, policy.actions, args)
            if op.action == 'lark-shared':
                lark_guidance.reference(matched, 'SKILL.md', 0, domains, heads)
                saved['_resolved_skill'] = matched
            if argv[:2] == ['im', '+messages-send']:
                if sum(flag in argv for flag in ('--user-id', '--chat-id')) != 1:
                    lark_guidance.fail('一条消息须指定一名用户或一个群聊。本人用 --user-id me。')
                if sum(flag in argv for flag in ('--text', '--markdown', '--content')) != 1:
                    lark_guidance.fail('请只选择 --text、--markdown、--content 中的一种提供消息正文。')
                lark_search.check_digest_sources(run)
        return saved, risk, args
    except (work_apps.AdapterError, ValueError):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', lark_guidance.command_error(argv, heads)) from None


def check_action(db, run, row, allowed):
    if row.kind == 'reflect' and row.name == 'reflect' and not row.arguments.get('candidate_file_id'):
        return
    if row.kind != 'tool':
        raise ModelCallError('TASK_ACCESS_REVOKED', '飞书技能任务不允许委派其他工具')
    values = {
        k: v for k, v in row.arguments.items()
        if k not in {'summary', 'task_id', '_risk', '_account_label', '_resolved_skill', '_date_window'}
    }
    saved, _, _ = parse(db, run, row.name, values, allowed)
    if '_resolved_skill' not in row.arguments:  # 兼容已通过旧版逐项授权的检查点
        saved.pop('_resolved_skill', None)
    if saved != {k: v for k, v in row.arguments.items() if k not in {'summary', 'task_id'}}:
        raise ModelCallError('INTEGRATION_REVOKED', '账号或命令范围已变化，请重新选择')


def execute(job, ident):
    from app.modules.agents.document_workspace import operation

    writing = False
    try:
        with SessionFactory.begin() as db:
            run, row = operation(db, job, ident)
            op = db.get(IntegrationOperation, UUID(run.request['_integration']))
            policy = access.policy_row(db, run.org_id, 'feishu')
            if row.name == 'lark_reference':
                return lark_guidance.reference(
                    row.arguments['key'], row.arguments.get('path', 'SKILL.md'),
                    row.arguments.get('offset', 0), lark_tools.scope(op.action, policy.actions),
                    lark_tools.business_heads(op.action, policy.actions),
                )
            account = access.account_row(db, run.org_id, run.owner_id, 'feishu')
            risk, args = lark_tools.command(
                row.arguments['argv'],
                lark_tools.scope(op.action, policy.actions),
                explorer=op.action in lark_tools.META,
            )
            identity = access.unseal(account)
            profile = identity['credential']
            work_apps._check(lark_runtime.is_profile(profile), 'expired')
            if risk == 'help':
                heads = (None if op.action in {'lark-openapi-explorer', 'lark-skill-maker'}
                         else lark_tools.business_heads(op.action, policy.actions))
                return lark_tools.safe_result(lark_tools.help_index(args[0], heads=heads), profile)
            writing = risk in ('write', 'high-risk-write')
            if writing:
                # Commit before spawning. If the worker loses its lease, the
                # next worker cannot submit the same approved write again.
                if row.result.get('_lark_dispatched'):
                    raise ModelCallError('LARK_OUTCOME_UNKNOWN', '上次飞书操作的结果待核对，已阻止重发')
                row.result = {**row.result, '_lark_dispatched': True}
                if risk == 'high-risk-write':
                    args.append('--yes')
            account.last_used_at = access.now()
        if (args[:2] == ['im', '+messages-send'] and '--user-id' in args
                and args[args.index('--user-id') + 1] == 'me'):
            args[args.index('--user-id') + 1] = lark_runtime.self_recipient(profile, identity['subject'])
        elif risk != 'schema':
            work_apps._check(
                lark_runtime.status(profile)['subject'] == identity['subject'],
                'expired',
            )
        result = lark_runtime.run(profile, args, write=writing)
        if risk != 'schema':
            work_apps._check(result.get('ok') is True, 'unknown' if writing else 'denied')
        return {
            'command': args[0],
            'effect': risk,
            **lark_tools.safe_result(result, profile),
        }
    except work_apps.AdapterError as exc:
        if exc.code == 'expired':
            raise ModelCallError('INTEGRATION_REVOKED', '飞书账号已变化或登录失效，请重连') from None
        if writing and exc.code not in ('invalid', 'denied'):
            raise ModelCallError(
                'LARK_OUTCOME_UNKNOWN', '飞书未返回可靠回执，请先在飞书核对，勿重复提交'
            ) from None
        if exc.code == 'denied':
            raise ModelCallError(
                'LARK_DENIED',
                '飞书未允许该操作，请核对应用、账号和操作范围，不要绕过权限',
            ) from None
        raise ModelCallError(
            'INTEGRATION_CHECK_FAILED', '飞书 CLI 未能完成命令，请核对参数和授权状态'
        ) from None
