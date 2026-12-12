"""Bind guided skill inputs, tool boundaries and actual output checks to TaskRun."""
import json
from uuid import UUID

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.modules.skills import controlled_search
from app.modules.skills.contracts_runtime import validate_values


def config(saved):
    return (saved or {}).get('runtime', {})


def is_guided(saved):
    return config(saved).get('mode') == 'tool_guided'


def is_controlled_search(saved):
    return config(saved).get('adapter') == controlled_search.ADAPTER


def bound(request):
    selected = request.get('_selection', {})
    return selected.get('_skill') if selected.get('action') == 'skill_workflow' else None


def message_argument(saved):
    """Only a reviewed adapter can bind the current message to a tool argument."""
    return 'query' if is_controlled_search(saved) else None


def input_values(saved, raw, attachment_ids, content):
    runtime = config(saved)
    if not runtime['min_attachments'] <= len(attachment_ids) <= runtime['max_attachments']:
        minimum, maximum = runtime['min_attachments'], runtime['max_attachments']
        fail(422, 'SKILL_ATTACHMENT_COUNT', f'此技能需要 {minimum} 至 {maximum} 份附件')
    try:
        key = message_argument(saved)
        if key and key not in raw:
            raw = {**raw, key: content.strip()}
        values = validate_values(runtime['input_schema'], raw, defaults=True)
        if is_controlled_search(saved):
            values['query'] = values['query'].strip()
            if not values['query']:
                raise ValueError('请输入公开检索词')
        return values
    except ValueError as error:
        fail(422, 'SKILL_INPUT_INVALID', str(error))


def tool_keys(request, state):
    saved = bound(request)
    if not saved:
        return None
    runtime = config(saved)
    args = request.get('skill_arguments', {})
    flags = runtime['tool_flags']
    permitted = set(runtime['required_tool_keys']) | {
        name for name in runtime['optional_tool_keys'] if name not in flags or args.get(flags[name]) is True}
    return permitted - set(state.get('_skill_denied_tools', []))


def policy_tools(db, org_id, request, state):
    if (keys := tool_keys(request, state)) is None:
        return None, None
    return policy_scope(db, org_id, keys, config(bound(request))['required_tool_keys'])


def policy_scope(db, org_id, keys, required):
    from app.services.execution_policy import EFFECTS, org_policy

    _, policy = org_policy(db, org_id)
    keys = {name for name in keys if EFFECTS[name] not in policy.deny_effects}
    if not policy.allowed_sources or policy.restricted_external == 'deny':
        keys.discard('web_search')
    if set(required) - keys or 'model' in policy.deny_effects or 'model' in policy.ask_effects:
        raise ModelCallError('SKILL_REQUIRED_TOOL_UNAVAILABLE', '组织策略限制了该技能必需的工具或交付审阅')
    return keys, set(policy.allowed_sources)


def check_action(run, kind, name, arguments):
    if not (saved := bound(run.request)):
        return
    keys = tool_keys(run.request, run.state)
    if kind == 'delegate' or kind == 'tool' and name not in keys:
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '工具不属于当前发布版本、本轮输入或许可范围')
    if name == 'read_file' and not config(saved)['allow_workspace_files']:
        ids = {item['id'] for item in run.request.get('attachments', [])}
        file_id = arguments.get('file_id')
        if arguments.get('local_node_id') or not isinstance(file_id, str) or file_id not in ids:
            raise ModelCallError('TASK_TOOL_ARGUMENTS', '此技能仅读取本轮选择的附件')
    if name == 'read_package_resource' and arguments.get('skill_key') != saved['key']:
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '资源须属于本轮技能发布版本')


def verify_content(saved, content):
    runtime = config(saved)
    if runtime['output']['kind'] != 'structured':
        return
    try:
        values = json.loads(content)
        if not isinstance(values, dict):
            raise ValueError()
        validate_values(runtime['output_schema'], values)
    except (ValueError, OverflowError, RecursionError):
        raise ModelCallError('SKILL_OUTPUT_INVALID', '结构化交付未通过发布版本规定的 JSON 校验') from None


def check_candidate(saved, arguments):
    if config(saved)['output']['kind'] == 'artifact':
        if not arguments.get('candidate_file_id'):
            raise ModelCallError('SKILL_OUTPUT_INVALID', '请保存真实 Markdown 文件并引用文件 ID 审阅')
    elif config(saved)['output']['kind'] == 'structured':
        verify_content(saved, arguments.get('candidate', ''))


def check_delivery(db, run, state, content):
    if not (saved := bound(run.request)):
        return
    verify_content(saved, content)
    if config(saved)['output']['kind'] == 'artifact':
        checked = state.get('reviewed_file') or {}
        file = db.get(FileAsset, UUID(checked['file_id'])) if checked.get('file_id') else None
        if not file or file.status != 'ready' or not file.name.lower().endswith('.md'):
            raise ModelCallError('SKILL_OUTPUT_INVALID', '交付需要一份通过审阅且仍可用的 Markdown 文件')
