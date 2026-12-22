"""为规划决策构建与可执行动作匹配的结构化输出约束，供模型生成下一步动作。

输出结构约束只决定可以生成的参数，不能授予访问权限。
"""
import copy
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from pydantic_core import PydanticCustomError

from app.modules.agents.loop_contracts import CoordinatorAction
from app.modules.agents.planning_runtime import _schema, writing_source_action_ids


def reachable_definitions(schema: dict, definitions: dict) -> dict:
    """保留引用可达的全部定义，包括经由嵌套数据类型间接引用的定义。"""
    selected = {}
    # 递归遍历结构中的字典和列表，收集嵌套引用指向的类型定义。
    def visit(value):
        if isinstance(value, dict):
            ref = value.get('$ref', '')
            if ref.startswith('#/$defs/'):
                name = ref.rsplit('/', 1)[1]
                if name not in selected:
                    selected[name] = definitions[name]
                    visit(definitions[name])
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(schema)
    return selected


class DecisionSchema:
    """按动作规定模型生成时的必填字段。运行时仍兼容旧版顶层任务更新格式，事务执行器负责复核当前权限和审批状态。"""

    typed_tools = True

    # 从任务快照构造分支式决策语法。只向模型提供本轮可选的动作及参数结构；实际执行前仍须逐项核验权限与审批。
    def __init__(self, snapshot: dict[str, Any]):
        # Ollama 通过原生 format 字段接收完整输出语法。
        # 其他服务保留完整的提示词结构定义，以兼容不同协议。
        self.native_compact_prompt = snapshot['connection'].provider == 'ollama'
        base = _schema(CoordinatorAction.model_json_schema())
        definitions = copy.deepcopy(base.get('$defs', {}))
        properties = base['properties']
        branches = []

        # 为指定动作增加一条结构分支，约束该分支的字段及必填项。
        def branch(action: str, fields: dict[str, Any], required: list[str]):
            branches.append({'type': 'object', 'properties': {
                'action': {'type': 'string', 'const': action},
                'summary': {**properties['summary'], 'maxLength': 200}, **fields},
                'required': ['action', 'summary', *required], 'additionalProperties': False})

        questions = {**properties['questions'], 'minItems': 1}
        plan = {**properties['tasks'], 'minItems': 1}
        branch('ask', {'questions': questions}, ['questions'])
        state = snapshot['state']
        approved = bool(state.get('approved_version')) and state.get('approved_version') == state.get('plan_version')
        unfinished = [item['id'] for item in state.get('tasks', []) if item['status'] != 'completed']
        reviewing = bool(state.get('tasks')) and approved and not unfinished
        from app.modules.agents.research_budget import allowed_tool, materialization_required, progress
        from app.modules.agents import execution_budget
        materialize = materialization_required(state) or execution_budget.materialization_required(state)
        if not approved or not progress(state).get('closed') and not state.get('closing'):
            branch('plan', {'tasks': plan}, ['tasks'])
        self.allowed_tool_names = set()
        self.allowed_agent_keys = set()
        self.writing_source_ids = None
        if approved:
            from app.modules.agents.coordinator_capabilities import document_delivery, project_tools
            tools, hidden = project_tools(snapshot)
            if hidden and not materialize:
                available = [tool['name'] for tool in [*tools, *hidden]]
                branch('focus_tools', {'arguments': {'type': 'object', 'properties': {
                    'tools': {'type': 'array', 'items': {'type': 'string', 'enum': available},
                              'minItems': 1, 'maxItems': 3, 'uniqueItems': True}},
                    'required': ['tools'], 'additionalProperties': False}}, ['arguments'])
            identifiers = [item['id'] for item in state.get('tasks', [])]
            task_id = {'type': 'string', 'enum': ['', *identifiers]} if identifiers else properties['task_id']
            for tool in tools:
                name = tool['name']
                if not allowed_tool(state, name):
                    continue
                argument_schema = _schema(tool.get('parameters', {'type': 'object', 'properties': {}, 'additionalProperties': False}))
                if name == 'web_search':
                    source = argument_schema.get('properties', {}).get('source', {})
                    if source.get('enum') == []:
                        continue
                    # 不得回退到本次运行已停用的默认来源。
                    argument_schema['required'] = list(dict.fromkeys([*argument_schema.get('required', []), 'source']))
                if name == 'write_document_section':
                    references = argument_schema.get('properties', {}).get('source_action_ids')
                    if isinstance(references, dict) and references.get('type') == 'array':
                        identifiers = writing_source_action_ids(snapshot)
                        # 只限制交给模型的语法和索引大小；
                        # 忽略结构约束的服务若返回有效旧来源，仍用完整记录校验。
                        self.writing_source_ids = set(writing_source_action_ids(snapshot, limit=None))
                        if identifiers:
                            references['items'] = {**references.get('items', {}), 'enum': identifiers}
                        else:
                            # 旧证据清单缺失或为空时，也应保留写作工具。
                            # 未传引用或传入空列表时，由执行器选择证据。
                            references['maxItems'] = 0
                self.allowed_tool_names.add(name)
                nested = argument_schema.pop('$defs', {})
                for key, value in nested.items():
                    # 服务端使用固定的数据类型定义，模型提供的结构数据不会作为代码执行。
                    if key in definitions and definitions[key] != value:
                        raise ValueError('工具参数Schema定义冲突')
                    definitions[key] = value
                argument_name = 'Arguments_' + name
                definitions[argument_name] = argument_schema
                branch('tool', {'name': {'type': 'string', 'const': name},
                    'arguments': {'$ref': '#/$defs/' + argument_name}, 'task_id': task_id}, ['name', 'arguments'])
            delivery = document_delivery(snapshot)
            agents = [item for item in snapshot.get('agents', [])
                      if not (reviewing and delivery and item['key'] == 'reviewer')]
            from app.services.team_runs import enabled as parallel_team_enabled
            if 'delegate_team' in self.allowed_tool_names:
                # 并行工具也需要真实 member_key。只展示经权限检查的成员，不开放单人委派分支。
                self.allowed_agent_keys = {item['key'] for item in snapshot.get('agents', [])}
            elif agents and not materialize and not parallel_team_enabled(snapshot.get('request', {}).get('_expert')):
                self.allowed_agent_keys = {item['key'] for item in agents}
                from app.modules.agents.loop_tools import Delegate
                definitions['DelegateArguments'] = _schema(Delegate.model_json_schema())
                branch('delegate', {'name': {'type': 'string', 'enum': [item['key'] for item in agents]},
                    'arguments': {'$ref': '#/$defs/DelegateArguments'}, 'task_id': task_id}, ['name', 'arguments'])
            if unfinished and not materialize:
                definitions['TaskChange']['properties']['task_id'] = {'type': 'string', 'enum': unfinished}
                branch('update_tasks', {'changes': {**properties['changes'], 'minItems': 1}}, ['changes'])
            file_ids = [str(item['id']) for item in state.get('artifacts', []) if str(item.get('name', '')).lower().endswith('.md')]
            if delivery.get('candidate_file_id'):
                file_ids = [str(delivery['candidate_file_id'])]
            candidate = {'candidate_file_id': {'type': 'string', 'enum': file_ids}} if file_ids else {
                'candidate': {'type': 'string', 'minLength': 1, 'maxLength': 30000}}
            if not materialization_required(state) and not delivery.get('needs_assembly'):
                branch('reflect', {'arguments': {'type': 'object', 'properties': candidate,
                    'required': list(candidate), 'additionalProperties': False}, 'task_id': task_id}, ['arguments'])
        body = {'title': 'ExecutablePlannerDecision', 'anyOf': branches}
        self.schema = {**body, '$defs': reachable_definitions(body, definitions)}

    # 返回决策结构的独立副本，避免模型协议适配器修改共享定义。
    def model_json_schema(self) -> dict[str, Any]:
        return copy.deepcopy(self.schema)

    # 先解析通用协调动作，再核对该动作专属的约束；模型服务忽略生成语法时也能拒绝无效参数。
    def model_validate(self, value: Any) -> CoordinatorAction:
        # 参数校验、参数快照以及实际副作用由 apply_action 和 start_action 处理，
        # 执行时仍须核对当前身份、授权与租约。
        action = CoordinatorAction.model_validate(value)
        if (action.action == 'tool' and action.name == 'write_document_section'
                and self.writing_source_ids is not None and 'source_action_ids' in action.arguments):
            references = action.arguments['source_action_ids']
            try:
                valid = isinstance(references, list) and all(
                    str(UUID(str(reference))) in self.writing_source_ids for reference in references)
            except (ValueError, TypeError, AttributeError):
                valid = False
            if not valid:
                # 部分服务会忽略输出语法，先让现有执行器在重试额度内修复字段，
                # 再决定是否保存工具动作，避免持久化无效输入。
                raise ValidationError.from_exception_data('ExecutablePlannerDecision', [{
                    'type': PydanticCustomError('source_action_ids_require_successful_evidence',
                        'source_action_ids must reference successful source actions from this run'),
                    'loc': ('arguments', 'source_action_ids'), 'input': None}])
        return action
