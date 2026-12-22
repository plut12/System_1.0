"""根据当前动作筛选规划模型可见的工具，并提供发现其他工具的入口。

工具投影只影响模型可见的选项，真正执行时仍需核对可用性和事务内授权；任务标题或主题关键词不决定工作流。
"""
from app.integrations.models import ModelCallError
from app.modules.agents.research_budget import allowed_tool, materialization_required
from app.modules.agents import execution_budget

CONTINUATIONS = {
    'web_search': ('web_search', 'write_document_section'),
    'write_document_section': ('write_document_section', 'assemble_document'),
    'assemble_document': ('export_document', 'write_document_section'),
    'export_document': ('export_document', 'write_document_section'),
    'save_markdown': ('write_document_section', 'export_document'),
    'load_skill': ('execute_skill', 'read_package_resource'),
    'list_files': ('read_file', 'write_document_section'),
    'read_file': ('read_file', 'record_material_note', 'write_document_section'),
    'record_material_note': ('read_file', 'record_material_note', 'write_document_section'),
}


def document_delivery(snapshot: dict) -> dict:
    """在选择动作时体现最新文档要求，真正执行时再核对数据库记录。"""
    latest = snapshot.get('latest_document')
    if not latest:
        return {}
    needs_assembly = latest.get('needs_assembly', False)
    return {'needs_assembly': needs_assembly,
            'candidate_file_id': None if needs_assembly else latest['file']['id'],
            'latest_action_id': latest['action_id']}


# 按本次运行的预算、检索暂停状态及可用来源筛选工具，生成当前可供模型选择的集合。
def eligible_tools(state: dict, tools: list[dict]) -> list[dict]:
    # 检查搜索工具声明的来源中是否仍有未停用项，防止选择所有来源都不可用的工具。
    def has_sources(tool):
        if tool['name'] != 'web_search':
            return True
        sources = tool.get('parameters', {}).get('properties', {}).get('source', {}).get('enum')
        return sources is None or any(not state.get('search_health', {}).get(source, {}).get('blocked') for source in sources)
    return [tool for tool in tools if allowed_tool(state, tool['name'])
            and has_sources(tool)
            and (not execution_budget.materialization_required(state) or tool['name'] in execution_budget.SYNTHESIS_TOOLS)
            and not (state.get('closing') and (tool['name'] in {'web_search', 'execute_skill', 'delegate_team'}
                or tool['name'] == 'save_markdown' and state.get('closing_saves', 0) >= 1))]


# 根据已有动作、待交付文档和尚缺证据选取本轮工具，另行保留被精简的工具以供后续发现。
def project_tools(snapshot: dict) -> tuple[list[dict], list[dict]]:
    state = snapshot['state']
    tools = eligible_tools(state, snapshot['tools'])
    if snapshot['request'].get('connector') or snapshot['request'].get('_selection', {}).get('action') == 'skill_workflow':
        return tools, []
    current = next((item['id'] for item in state.get('tasks', []) if item['status'] != 'completed'), None)
    focus = state.get('_tool_focus', {})
    if materialization_required(state) or execution_budget.materialization_required(state):
        return tools, []
    if focus.get('task_id') == current and focus.get('plan_version') == state.get('plan_version'):
        names = focus.get('names', [])
    elif state.get('tasks') and current is None:
        delivery = document_delivery(snapshot)
        names = ('assemble_document', 'write_document_section') if delivery.get('needs_assembly') else (
            'export_document', 'read_file', 'write_document_section')
    else:
        last = next((item.get('name') for item in reversed(state.get('observations', []))
                     if item.get('kind') == 'tool'), '')
        names = CONTINUATIONS.get(last, (last,)) if last else ('web_search', 'write_document_section', 'list_files')
    chosen = [tool for tool in tools if tool['name'] in names or (current is not None and tool['name'] == 'delegate_team')]
    if not chosen:
        chosen = tools[:2]
    hidden = [tool for tool in tools if tool not in chosen]
    return chosen, hidden


# 校验模型请求关注的工具是否存在且当前可用，再更新运行中的工具选择。
def select_focus(state: dict, arguments: dict, tools: list[dict]) -> None:
    names = arguments.get('tools')
    available = {tool['name'] for tool in eligible_tools(state, tools)}
    if (set(arguments) != {'tools'} or not isinstance(names, list) or not 1 <= len(names) <= 3
            or any(not isinstance(name, str) or name not in available for name in names)
            or len(set(names)) != len(names)):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', 'focus_tools需要1至3个当前可用且不重复的工具名称')
    focus = {'task_id': next((item['id'] for item in state['tasks'] if item['status'] != 'completed'), None),
             'plan_version': state['plan_version'], 'names': names}
    if state.get('_tool_focus') == focus:
        raise ModelCallError('TASK_INVALID_ACTION', '这些能力已加载，请执行具体动作')
    state['_tool_focus'] = focus
