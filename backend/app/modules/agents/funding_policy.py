"""在已发布的项目专家任务中识别国自然申请材料，约束交付和工具范围。"""
import re

from app.integrations.models import ModelCallError

ADVISOR = ('nsfc-application-advisor', 'R13')
APPLICATION_ROLES = {('project-proposal', 'R03'), ('research-fund-application', 'R14'),
                     ('project-initiation-team', 'T01')}
NSFC = re.compile(r'国家自然科学基金|国自然|(?<![a-z0-9])NSFC(?![a-z0-9])'
                  r'|National Natural Science Foundation of China', re.IGNORECASE)
OTHER_FUNDER = re.compile(r'省(级)?自然科学基金|省市联合基金|校内科研基金')
FUNDER_SWITCH = re.compile(r'(?:改申|改用|改为|切换到|切换至|切换为)\s*([^，。；,;\n]{1,60})')
REFERENCE_ONLY = re.compile(r'(?:仅|只)(?:供|作|用于)?参考')
APPLICATION_TITLE = re.compile(r'申请|申报|指南|application|proposal', re.IGNORECASE)
AUXILIARY_TOOLS = {'read_file', 'list_files', 'record_material_note', 'read_package_resource',
                   'load_skill', 'save_markdown'}
AUXILIARY_NAMES = ('提纲', '核查', '预评', '问题单', '清单', '辅导', '使用记录')
INSTRUCTION = ('本轮适用国家自然科学基金申请辅导。申请书由申请人本人撰写。'
               '即使原请求要求整稿、逐节代写或 Word，交付目标仍为自写提纲、材料与文献核查、'
               '申请人原稿的预评问题及 AI 使用核查记录。由当前角色完成辅导。核查候选产物时以此范围为准，'
               '需要文件时仅另存具备对应名称的 Markdown 辅助材料。')
REVIEW_INSTRUCTION = INSTRUCTION + '发现候选产物把代写正文当作申请书或申请书章节交付时，应退回为自写提纲或原稿核查。'


def _identity(request: dict) -> tuple | None:
    profile = request.get('_expert') or {}
    if profile.get('expert_release'):
        return profile.get('key'), profile.get('research_code')


def record_attachment_title(request: dict, state: dict, result: dict) -> None:
    if _identity(request) not in APPLICATION_ROLES or result.get('offset') != 0 or state.get('_nsfc_attachment'):
        return
    if not any(result.get('file_id') == item['id'] for item in request.get('attachments', [])):
        return
    lines = result.get('content', '')[:400].strip().splitlines()
    # 文件读取结果可能在正文前附一行定位标记。
    if lines and lines[0].startswith('[') and lines[0].rstrip().endswith(']') and not NSFC.search(lines[0]):
        lines = lines[1:]
    title = next((line.strip() for line in lines if line.strip()), '')
    if NSFC.search(title) and APPLICATION_TITLE.search(title):
        state['_nsfc_attachment'] = True


def _changed_to_other_funder(content: str) -> bool:
    switch = FUNDER_SWITCH.search(content)
    if not switch or not OTHER_FUNDER.search(switch[1]) or NSFC.search(switch[1]):
        return False
    return not NSFC.search(content) or bool(REFERENCE_ONLY.search(content))


def assisted(request: dict, state: dict | None = None) -> bool:
    identity = _identity(request)
    if identity == ADVISOR:
        return True
    if identity not in APPLICATION_ROLES:
        return False
    clarifications = (state or {}).get('clarifications', [])
    current = [*(reply.get('text') or '' for reply in reversed(clarifications)), request.get('content') or '']
    for content in current:
        if _changed_to_other_funder(content):
            return False
        if NSFC.search(content):
            return True
    if (state or {}).get('_nsfc_attachment') or any(NSFC.search(file.get('name') or '')
                                                   for file in request.get('attachments', [])):
        return True
    if OTHER_FUNDER.search(request.get('content') or ''):
        return False
    # 同一会话中继续分节时，沿用最近明确提及的申请文种。
    for item in reversed(request.get('history') or []):
        content = item.get('content')
        if item.get('role') != 'user' or not isinstance(content, str):
            continue
        if _changed_to_other_funder(content) or (OTHER_FUNDER.search(content) and not NSFC.search(content)):
            break
        if NSFC.search(content):
            return True
    return False


def check_action(request, state, kind, name, arguments, *, code='TASK_TOOL_ARGUMENTS'):
    if not assisted(request, state):
        return
    if kind == 'delegate' or (kind == 'tool' and name not in AUXILIARY_TOOLS):
        raise ModelCallError(code, INSTRUCTION)
    if kind == 'tool' and name == 'save_markdown':
        title = arguments.get('name')
        if not isinstance(title, str) or not any(term in title for term in AUXILIARY_NAMES):
            raise ModelCallError(code, '请将文件命名为自写提纲、证据核查表、预评问题单或 AI 使用记录。')
