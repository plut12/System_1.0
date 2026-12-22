"""维护版本化规划状态，从检查点、工具和观察结果重建符合预算的模型上下文。"""
import copy
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from app.integrations.models import ModelCallError
from app.modules.agents import idea_mining
from app.modules.agents.harness import schema_messages
from app.services.context_builder import estimate, input_budget
from app.services.conversation_memory import completed_history


def refresh_runtime(state: dict[str, Any], *, phase: str | None = None) -> dict[str, Any]:
    """工作清单用于确定下一步关注项，任务完成仍需有实际执行证据。"""
    approved = bool(state.get('approved_version')) and state.get('approved_version') == state.get('plan_version')
    current = next((item for item in state.get('tasks', []) if item['status'] != 'completed'), None)
    runtime = {**state.get('runtime', {}), 'version': 2,
        'phase': phase or ('planning' if not approved else 'executing' if current else 'reviewing'),
        'current_task_id': current['id'] if current else None}
    runtime.setdefault('stagnant_rounds', 0)
    state['runtime'] = runtime
    return runtime


def upgrade_state(state: dict[str, Any]) -> dict[str, Any]:
    """适配旧检查点时保留当时的计划、审批和动作记录。"""
    value = copy.deepcopy(state)
    value['protocol_version'] = 2
    value.setdefault('plan_approval', 'manual')
    if 'clarifications' not in value:
        value['clarifications'] = [item['user_response'] for item in value.get('observations', [])
            if item.get('user_response', {}).get('decision') in {'answer', 'revise'}
            or item.get('user_response', {}).get('text')]
    refresh_runtime(value)
    return value


# 递归精简模型输入中的结构描述，保留参数字段和约束，减少工具目录占用。
def _schema(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: ({name: _schema(definition) for name, definition in item.items()}
                if key in {'properties', '$defs'} and isinstance(item, dict) else _schema(item))
            for key, item in value.items() if key not in {'title', 'description', 'examples'}}
    if isinstance(value, list):
        return [_schema(item) for item in value]
    return value


# 将单个动作的结果压缩为有限的观察数据，供协调器重建近期执行上下文。
def _observation(item: dict[str, Any], *, research_ids: frozenset[str] = frozenset(),
                 team_package: bool = False) -> dict[str, Any] | None:
    if 'user_response' in item:
        return None  # 用户补充的澄清信息单独持久保存，构造上下文时必须保留。
    value = {key: item[key] for key in ('id', 'kind', 'name', 'rejected_action', 'message', 'action') if key in item}
    result = item.get('result')
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            result = {'excerpt': result[:1000], 'excerpt_only': True}
    if isinstance(result, dict):
        if item.get('name') in {'github_list_open_prs', 'github_get_pr_summary', 'lark_cli', 'lark_reference'}:
            value['result'] = result
        elif item.get('name') in {'research_rate', 'project_budget', 'project_field_check'}:
            value['result'] = result
        elif item.get('name') == 'delegate_team' and 'members' in result:
            value['result'] = result
        elif item.get('name') == 'web_search':
            value['result'] = {key: result[key] for key in ('source', 'query', 'query_version', 'context_items_omitted', 'note', 'error', 'code') if key in result}
            value['result']['returned_items'] = len(result.get('items', [])) + result.get('context_items_omitted', 0)
            # 引用已单独存入来源清单，
            # 因此在路由观察记录中无需再复制每批搜索结果。
        else:
            value['result'] = {key: result[key] for key in ('file', 'file_id', 'path', 'release_id', 'sha256', 'characters', 'passed',
                'findings', 'code', 'error', 'next_action', 'offset', 'next_offset', 'total_characters',
                'truncated', 'page_count', 'note') if key in result}
            for key in ('content', 'text', 'summary', 'excerpt'):
                if isinstance(result.get(key), str):
                    value['result'][key] = result[key][:1000]
                    value['result']['excerpt_only'] = True
            if (team_package and item.get('name') == 'read_package_resource'
                    and str(result.get('path')).endswith('/references/workflows.json')
                    and isinstance(result.get('content'), str)):
                value['result']['content'] = result['content'][:6000]
                value['result']['excerpt_only'] = len(result['content']) > 6000
            if (research_ids and item.get('name') == 'read_file' and result.get('file_id') in research_ids
                    and type(result.get('offset')) is int and value['result'].get('content')):
                # 工具读取区间可能比本次协调器实际看到的摘录长。
                start = result['offset']
                end = start + len(value['result']['content'])
                value['result']['visible_range'] = [start, end]
                if item.get('id'):
                    value['result']['source_action_id'] = item['id']
                value['result']['excerpt_only'] = start != 0 or end != result.get('total_characters')
        value['result'] = json.dumps(value['result'], ensure_ascii=False)
    return value


def writing_source_action_ids(snapshot: dict[str, Any], *, limit: int | None = 24) -> list[str]:
    """仅从本运行成功的来源动作提取引用索引。生成用索引至多列出单节可引用的 24 个来源；省略引用或传空列表时，写作器仍可从完整清单选取，并在使用前复核当前权限与文件版本。"""
    identifiers = {}
    for ledger in ('evidence', 'material_sources'):
        for entry in snapshot.get(ledger) or []:
            try:
                identifier = str(UUID(str(entry.get('action_id', ''))))
            except (ValueError, TypeError, AttributeError):
                continue
            identifiers[identifier] = None
    values = list(identifiers)
    return values if limit is None else values[-limit:] if limit else []


# 在长度上限内描述工具用途，对写作等关键工具保留可执行的来源要求。
def _tool_description(tool: dict[str, Any], limit: int) -> str:
    if tool['name'] == 'write_document_section':
        # 两种精简工具目录都必须保留执行写作所需的来源字段。
        # 参数类型和范围已由输出语法提供，目录里无需重复冗长的类型定义。
        return ('生成章节并保存Markdown，不在决策JSON写正文。source_action_ids仅选evidence_actions内本任务成功的'
                'web_search/read_file/record_material_note动作，不能填生成稿动作ID；省略或[]自动选择已有证据。')
    return str(tool.get('description', ''))[:limit]


def _tool_index(tool: dict[str, Any]) -> dict[str, Any]:
    """输入目录只提供索引，完整参数约束由模型输出语法提供。"""
    parameters = tool.get('parameters', {})
    return {'name': tool['name'], 'description': _tool_description(tool, 100),
        'parameters': {'type': 'object', 'required': parameters.get('required', []),
        'properties': {name: {key: definition[key] for key in ('type', 'enum') if key in definition}
            for name, definition in parameters.get('properties', {}).items()}}}


def compact_feishu(request, observations):
    """Keep actual CLI evidence ahead of reloadable skill instructions."""
    cli = request.get('connector') or {}
    if cli.get('service') != 'feishu':
        return False
    if cli.pop('skill_guides', None):
        return True
    if cli.pop('shared', None):
        cli['shared_reference'] = 'lark-shared/SKILL.md'
        return True
    for field in ('manual', 'meeting'):
        doc = cli.get(field)
        if doc and len(doc['content']) > 1200:
            doc['content'] = doc['content'][:1200]
            doc['next_offset'] = 1200
            return True
    if any('description' in item for item in cli.get('available_skills', [])):
        for item in cli['available_skills']:
            item.pop('description', None)
        return True
    for item in observations:
        if item.get('name') not in {'lark_cli', 'lark_reference'} or not isinstance(item.get('result'), str):
            continue
        try:
            data = json.loads(item['result'])
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get('content'), str) and len(data['content']) > 1200:
            data.update(content=data['content'][:1200], truncated=True)
            if item['name'] == 'lark_reference':
                data['next_offset'] = data['offset'] + 1200
            item['result'] = json.dumps(data, ensure_ascii=False)
            return True
    return False


def coordinator_context(snapshot: dict[str, Any], instruction: str, schema: Any) -> list[dict[str, str]]:
    """完整保留任务要求，只移除可重建的副本，审计记录仍须保存。"""
    state = snapshot['state']
    runtime = refresh_runtime(copy.deepcopy(state))
    originals = state.get('observations', [])
    coverage = snapshot.get('research_coverage')
    research_ids = frozenset(entry['file_id'] for entry in coverage['files']) if coverage else frozenset()
    team_package = (snapshot.get('request', {}).get('_expert') or {}).get('research_code') in {'T01', 'T02', 'T03'}
    observations = [value for item in originals[-6:] if (value := _observation(
        item, research_ids=research_ids, team_package=team_package)) is not None]
    all_evidence = snapshot.get('evidence', [])
    feishu = (snapshot['request'].get('connector') or {}).get('service') == 'feishu'
    # 飞书消息直接从协调器生成。提供有界摘要，避免只凭标题编写资讯。
    fields = ('action_id', 'source', 'title', 'url', 'published') + (('summary',) if feishu else ())
    mining = not feishu and idea_mining.enabled(snapshot.get('expert'))
    if mining:
        evidence = idea_mining.literature(all_evidence, cited=(snapshot.get('working_draft') or {}).get('content', ''))
    else:
        evidence = [{key: entry.get(key) for key in fields} for entry in all_evidence[:8 if feishu else 4]]
    source_actions = writing_source_action_ids(snapshot)
    from app.modules.agents.coordinator_capabilities import document_delivery, project_tools
    _, hidden = project_tools(snapshot)
    if not state.get('approved_version') or state.get('approved_version') != state.get('plan_version'):
        hidden = snapshot['tools']  # 规划阶段只需工具索引，完整参数结构留给执行时使用。
    draft = snapshot.get('working_draft') or {}
    request = {key: copy.deepcopy(value) for key, value in snapshot['request'].items() if not key.startswith('_')}
    request['history'] = completed_history(request.get('history'))
    payload = {'now_utc': datetime.now(UTC).isoformat(), 'request': request,
        'clarifications': copy.deepcopy(state.get('clarifications', [])),
        'tasks': copy.deepcopy(state.get('tasks', [])),
        'plan_approval': state.get('plan_approval', 'manual'),
        'material_sources': [{key: value for key, value in item.items() if key not in {'finding', 'quote'}}
            for item in snapshot.get('material_sources', [])],
        'material_notes': copy.deepcopy(snapshot.get('material_notes', [])[-12:]),
        'approved': bool(state.get('approved_version')) and state.get('approved_version') == state.get('plan_version'),
        'runtime': {key: value for key, value in runtime.items() if key not in {'context', 'model_metrics'}},
        'observations': observations, 'evidence': evidence,
        'evidence_actions': source_actions, 'evidence_is_index': True,
        'evidence_count': snapshot.get('evidence_total', len(snapshot.get('evidence', []))),
        'artifacts': copy.deepcopy(state.get('artifacts', [])),
        'document_parts': copy.deepcopy(snapshot.get('document_parts', [])),
        'document_delivery': document_delivery(snapshot),
        'file_read_progress': copy.deepcopy(snapshot.get('file_read_progress', [])),
        'working_draft': {key: draft[key] for key in ('action_id', 'file', 'sha256', 'characters') if key in draft} or None,
        'last_review': copy.deepcopy(snapshot.get('last_review')), 'reviewed': state.get('reviewed', False),
        'search_status': copy.deepcopy(state.get('search_health', {})), 'closing': bool(state.get('closing')),
        'execution_budget': {'used': snapshot['rounds'], 'limit': snapshot.get('round_limit', 32)},
        'available_tools': [_tool_index(tool) if getattr(schema, 'typed_tools', False)
            else {**tool, 'parameters': _schema(tool.get('parameters', {}))} for tool in snapshot['tools']
            if getattr(schema, 'allowed_tool_names', None) is None or tool['name'] in schema.allowed_tool_names],
        'available_agents': [{key: item[key] for key in ('key', 'name', 'description', 'source_name') if key in item}
                             for item in snapshot['agents'] if getattr(schema, 'allowed_agent_keys', None) is None
                             or item['key'] in schema.allowed_agent_keys],
        'discoverable_tools': [{'name': tool['name'], 'description': _tool_description(tool, 70)} for tool in hidden],
        'available_skills': [{key: item[key] for key in ('key', 'name', 'description', 'source_name', 'release_id', 'release_no')
                              if key in item} for item in snapshot['skills'][:12]],
        'loaded_skill_methods': copy.deepcopy(snapshot.get('loaded_skill_methods', []))}
    if coverage:
        payload['research_coverage'] = coverage
        # save_markdown 仅有工作稿，不能沿用分章组稿的交付指针。
        if draft.get('file') and not payload['document_delivery'] and 'content' in draft:
            payload['document_delivery'] = {'needs_assembly': False, 'candidate_file_id': draft['file']['id'],
                                            'latest_action_id': draft['action_id']}
            payload['closing_save_used'] = bool(state.get('closing') and state.get('closing_saves'))
    if snapshot.get('expert'):
        from app.modules.workbuddy.runtime import package_summary
        payload['package'] = package_summary(snapshot['expert'])
    if snapshot.get('skill_workflow'):
        payload['skill_workflow'] = snapshot['skill_workflow']
        payload['loaded_skill_resources'] = copy.deepcopy(snapshot.get('loaded_skill_resources', []))
    elif snapshot.get('loaded_skill_resources'):
        payload['loaded_skill_resources'] = copy.deepcopy(snapshot['loaded_skill_resources'])
    _, budget = input_budget(snapshot['connection'].provider, snapshot['window'], snapshot['connection'].max_tokens)
    omitted_sources = max(0, payload['evidence_count'] - len(evidence))
    omitted_observations = max(0, sum('user_response' not in item for item in originals) - len(observations))
    compacted = request['history'] != (snapshot['request'].get('history') or [])
    # load_skill 可再次点选角色已预载的同一规程。小窗口内保留系统消息中的全文与动作记录。
    preloaded = [method for method in payload['loaded_skill_methods']
                 if coverage and payload.get('package', {}).get('name') and not method.get('required')
                 and method.get('instructions') and method['instructions'] in instruction]
    while True:
        messages = [{'role': 'system', 'content': instruction},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}]
        used = estimate(schema_messages(messages, schema))
        metrics = {'budget_tokens': budget, 'estimated_tokens': used, 'compacted': compacted,
            'omitted_observations': omitted_observations,
            'omitted_sources': omitted_sources, 'source_count': payload['evidence_count'],
            'estimation': 'conservative_utf8_bytes', 'max_output_tokens': snapshot['connection'].max_tokens,
            'tool_count': len(payload['available_tools'])}
        snapshot['context_metrics'] = metrics
        if used <= budget - 1024:
            return messages
        compacted = True
        if mining and idea_mining.shorten(evidence):
            continue
        if request.get('history'):
            del request['history'][:2]
        elif preloaded:
            method = preloaded.pop()
            method.pop('instructions')
            method['preloaded'] = True
        elif coverage and any('description' in item for item in payload['available_skills']):
            # 多技能插件按原名匹配预载规程，调用仍使用租户内实际 key。先缩说明再移除条目。
            for item in payload['available_skills']:
                item.pop('description', None)
        elif payload['available_skills']:
            payload['available_skills'].pop()
        elif payload['available_agents'] and not team_package:
            payload['available_agents'].pop()
        elif feishu and compact_feishu(request, observations):
            continue
        elif evidence:
            evidence.pop()
            omitted_sources += 1
        elif len(observations) > 2:
            observations.pop(0)
            omitted_observations += 1
        elif payload['document_parts']:
            payload['document_parts'].pop(0)
        elif len(payload.get('loaded_skill_resources', [])) > 1:
            payload['loaded_skill_resources'].pop(0)
        elif any(not method.get('required') and not method.get('preloaded') for method in payload['loaded_skill_methods']):
            method = next(item for item in payload['loaded_skill_methods']
                          if not item.get('required') and not item.get('preloaded'))
            if len(method.get('instructions', '')) > 1000:
                method['instructions'] = method['instructions'][:1000]
                method['excerpt_only'] = True
                method['note'] = '规程仅为摘录；需要完整方法时重新load_skill，原规程仍保存于动作快照。'
            else:
                payload['loaded_skill_methods'].remove(method)
        elif payload['material_notes']:
            payload['material_notes'].pop(0)
        elif payload['material_sources']:
            payload['material_sources'].pop(0)
        elif payload['artifacts']:
            payload['artifacts'].pop(0)
        elif observations:
            observations.pop(0)
            omitted_observations += 1
        else:
            raise ModelCallError('TASK_CONTEXT_TOO_LARGE', '任务要求、已确认计划或必要能力定义超过模型输入预算；已排除可恢复的观察和来源副本')
