"""按动作类别累计执行开销，为最终写作预留额度并约束后续动作。

达到预算上限不会自动将任务标为完成。
"""
from app.core.config import get_settings
from app.integrations.models import ModelCallError

SYNTHESIS_TOOLS = {'write_document_section', 'save_markdown', 'assemble_document', 'export_document'}


# 将工具、审阅和其他动作归入对应预算类别，供持久计数使用。
def category(action) -> str:
    if action.action == 'reflect':
        return 'review'
    if action.action != 'tool':
        return 'control' if action.action in {'plan', 'focus_tools', 'update_tasks'} else action.action
    return ('reading' if action.name in {'read_file', 'read_package_resource', 'load_skill'} else
            'writing' if action.name in SYNTHESIS_TOOLS else 'search' if action.name == 'web_search' else 'tool')


# 累计各类动作消耗并更新已用及剩余轮次，后续决策沿用同一份开销记录。
def record(state: dict, action, rounds: int, limit: int) -> None:
    runtime = state.setdefault('runtime', {})
    budget = runtime.setdefault('budget', {'counts': {}})
    counts = budget['counts']
    counts['unclassified'] = max(0, rounds - 1 - sum(value for key, value in counts.items() if key != 'unclassified'))
    key = category(action)
    counts[key] = counts.get(key, 0) + 1
    budget.update(used=rounds, limit=limit, remaining=max(0, limit - rounds))


# 结合剩余额度、动作分布及现有产物判断是否应停止探索，为写作和交付留出轮次。
def should_close(state: dict, rounds: int, limit: int) -> bool:
    if state.get('protocol_version', 1) < 2 or not state.get('approved_version'):
        return False
    cfg = get_settings()
    counts = state.get('runtime', {}).get('budget', {}).get('counts', {})
    return (limit - rounds <= cfg.agent_synthesis_reserved_rounds
            or not state.get('artifacts') and counts.get('control', 0) >= cfg.agent_control_round_limit)


# 判断运行是否已经进入收尾却仍缺少可交付的文件或候选内容。
def materialization_required(state: dict) -> bool:
    return bool(state.get('closing') and not state.get('artifacts') and not state.get('reviewed_content'))


# 需要形成产物时限制下一步动作，避免把剩余额度继续花在重复探索上。
def enforce(state: dict, action) -> None:
    if materialization_required(state) and action.action not in {'ask', 'reflect'}:
        if action.action != 'tool' or action.name not in SYNTHESIS_TOOLS:
            raise ModelCallError('TASK_SYNTHESIS_REQUIRED', '已预留成稿与检查预算，请先保存已有材料的整理稿；无法满足要求时说明缺口并提问')
