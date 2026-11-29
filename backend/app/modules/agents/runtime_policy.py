"""为规划协调器选择执行策略，并依据已确认的任务状态协调计划变更。

选择协调策略不会代替审批或工具权限检查。
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class CoordinatorPolicy:
    automatic_plan: bool
    role_instruction: str = ''


# 根据计划审批方式和所选专家的角色说明构造本次协调策略。
def resolve(state: dict, expert: dict | None = None) -> CoordinatorPolicy:
    from app.modules.workbuddy.runtime import role_policy
    return CoordinatorPolicy(state.get('plan_approval') == 'automatic', role_policy(expert) if expert else '')


def reconcile_plan(previous: list[dict], proposed: list[dict]) -> list[dict]:
    """任务标识、标题和验收标准全部一致时才复用已保存的进度。"""
    saved = {item['id']: item for item in previous}
    return [{**item, 'status': saved[item['id']]['status'] if item['id'] in saved
             and all(item[key] == saved[item['id']][key] for key in ('title', 'acceptance')) else 'pending'}
            for item in proposed]
