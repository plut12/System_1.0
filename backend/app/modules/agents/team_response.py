"""科研专家团的成员短评约束。只把字数要求传给成员，不扩大可见的任务和材料。"""
import re


# 负责人对每条成员结果的可见窗口。短评必须能完整进入该窗口。
COORDINATOR_CHARS = 1600
_MEMBER_LIMIT = re.compile(
    r'(?:成员|组员|团员|每人|(?:每|各)[名位个]?专家|每[条份段则]短评)'
    r'(?P<scope>[^\d，,。；;！!？?\n]{0,24}?)'
    r'(?P<size>\d{1,6}|[零一二三四五六七八九十百千两]{1,7})\s*(?:个\s*)?汉?字(?:符)?(?P<suffix>以内|内|以上|左右)?'
)
_OTHER_SCOPE = re.compile(r'负责人|组长|汇总|成稿|正文|报告|附件|原文|摘录|材料|上下文|不少于|至少|下限|不限')
_UPPER_BOUND = re.compile(r'(?:最多|至多|不超过?|不多于|不得超过|控制在|限制?|≤|<=)(?:为|是|在)?[:：]?$')


def _count(value: str) -> int:
    if value.isdecimal():
        return int(value)
    total, digit = 0, None
    units = {'十': 10, '百': 100, '千': 1000}
    for char in value.replace('两', '二'):
        if char in units:
            total += (digit or 1) * units[char]
            digit = None
        else:
            digit = '零一二三四五六七八九'.index(char)
    return total + (digit or 0)


def member_limit(request: dict) -> int | None:
    """只识别已发布的内置科研团。旧版保留原角色的 300 字默认值。"""
    from app.modules.agents.bundled_experts import ENTRIES, TEAM_ROLES

    profile = request.get('_expert') or {}
    key = profile.get('key')
    entry = ENTRIES.get(key)
    package = profile.get('package') or {}
    release = profile.get('expert_release') or {}
    if (not entry or entry.code not in TEAM_ROLES or profile.get('research_code') != entry.code
            or package.get('name') != key or profile.get('team_execution') != 'parallel'
            or not release.get('release_id') or release.get('expert_type') != 'team' or release.get('agent_key') != key):
        return None
    # 用户给负责人的成稿上限、附件内容和前面轮次中的数字不约束本次成员短评。
    limits = []
    for match in _MEMBER_LIMIT.finditer(request.get('content', '')):
        scope = ''.join(match['scope'].split())
        if _OTHER_SCOPE.search(scope) or match['suffix'] in ('以上', '左右'):
            continue
        if match['suffix'] or _UPPER_BOUND.search(scope):
            size = _count(match['size'])
            if size > 0:
                limits.append(size)
    default = 300 if package.get('version') == '1.0.0' else 100
    return min(COORDINATOR_CHARS, min(limits, default=default))


def comment_instruction(instruction: str, limit: int, *, previous_size: int | None = None) -> str:
    correction = ''
    if previous_size is not None:
        correction = f'上次返回 {previous_size} 字，超过上限，未被采纳。请依据原材料重新写一条更短的完整意见。'
    return (instruction + '\n\n' + correction
            + f'本次成员短评全文最多 {limit} 字，数字、标点和空格都计入。尽量在 {max(1, limit * 2 // 3)} 字内完成。'
            '仅给负责人一段完整短评，不写标题、表格或过程。优先保留出处、关键数字与单位、判断及必要限定。'
            '证据不足或篇幅不够时只指出最关键的缺口及影响。不要截断数字、删去否定词或把未核事项写成结论。')
