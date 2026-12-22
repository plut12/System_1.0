"""按本次权限投影 CLI 的官方说明。原始技能包、校验值和业务命令白名单保持独立。"""

import re

from app.integrations import lark_tools
from app.integrations.models import ModelCallError
from app.integrations.work_apps import AdapterError

# 这些提示只决定优先加载的本地说明，绝不用于批准命令。
_HINTS = {
    'contact': r'本人|自己|给我发|身份|通讯录|联系人|同事|open_id|user_id|\bme\b|myself',
    'im': r'消息|私信|群聊|发给|发送给|\bim\b|message',
    'calendar': r'日历|日程|约会|calendar',
    'mail': r'邮件|邮箱|mail',
    'task': r'待办|任务清单|todo',
    'meeting': r'会议|妙记|meeting',
    'base': r'多维表格|多维表|bitable',
    'sheets': r'(?<!多维)表格|电子表|sheet',
    'doc': r'文档|云文档|docx?',
    'drive': r'云盘|云空间|文件夹|drive',
    'wiki': r'知识库|wiki',
    'approval': r'审批|approval',
    'attendance': r'考勤|打卡',
    'slides': r'演示文稿|幻灯片|ppt',
    'whiteboard': r'画板|白板',
    'okr': r'目标与关键结果|\bokr\b',
    'apps': r'飞书应用|应用管理',
    'event': r'事件订阅|事件定义',
    'note': r'会议纪要',
    'minutes': r'妙记',
    'workflow-standup-report': r'站会|日报',
    'workflow-meeting-summary': r'会议总结|会议摘要',
}

_IDENTITY_PAGE = 'references/lark-shared-identity-and-permissions.md'
_UNMANAGED = re.compile(
    r'\blark-cli\s+(?:auth|config|whoami|api|profile|plugin|doctor|setup|update|version|event\s+consume)\b'
    r'|--as\s+bot\b|--(?:profile|output|file|yes|dry-run)(?![\w-])'
)
_EXAMPLE = re.compile(r'\blark-cli\s+([a-z][\w-]*)(?:\s+(\+?[\w-]+))?(?:\s+([a-z][\w-]*))?')


def fail(message):
    raise ModelCallError('TASK_TOOL_ARGUMENTS', message)


def instructions(domains):
    lines = [
        '海工托管飞书。仅可用 lark_cli 的 argv 数组提交本次 domains 范围内的命令。',
        '系统固定使用已绑定的个人账号，每条业务命令单独确认。不要登录、改配置或使用原始 API。',
        '省略可执行文件名、身份、格式和确认选项。查询参数用 ["域","--help"] 或 ["schema","域.资源.方法"]。',
        '成功须核对实际回执，超时不重发。服务器不支持本地文件、脚本和终端交互。',
    ]
    if 'contact' in domains:
        lines.append('查询本人用 ["contact","+get-user"]，不要传用户 ID。'
                     '查联系人用 ["contact","+search-user","--query","姓名"]。')
    if 'im' in domains:
        lines.append('发送给本人用 ["im","+messages-send","--user-id","me","--markdown","正文"]。'
                     'me 在批准后由服务端核对绑定身份并解析，无需先查询或猜测 ID。'
                     '发给他人必须使用用户指定且已核对的对象。')
    return '\n'.join(lines)


def _supported(line, domains, heads):
    if _UNMANAGED.search(line):
        return False
    for domain, resource, verb in _EXAMPLE.findall(line):
        if domain == 'schema':
            continue
        if domain not in domains:
            return False
        if domain == 'event' and resource in {'list', 'schema'}:
            continue
        if heads is not None and (resource.startswith('+') or verb):
            head = f'{domain} {resource}' if resource.startswith('+') else f'{domain} {resource} {verb}'
            if head not in heads:
                return False
    return True


def reference(key, path, offset, domains, heads=None):
    """在分页前适配文档，翻页与重试都使用同一套偏移。"""
    def adapt(text):
        if key == 'lark-shared' and path in ('SKILL.md', _IDENTITY_PAGE):
            return instructions(domains)
        text = '\n'.join(line for line in text.split('\n') if _supported(line, domains, heads))
        return re.sub(r'[ \t]+--(?:as[ \t]+user|format[ \t]+json)\b', '', text) or '当前未开放该说明中的命令。'

    try:
        return lark_tools.reference(key, path, offset, transform=adapt)
    except (AdapterError, TypeError):
        fail('技能路径或页码无效。请使用技能 key 和目录内相对路径，入口为 SKILL.md。续读只用非空 next_offset。')


def command_error(argv, heads):
    """纠正信息只能取自命令索引，不包含模型传入的业务内容。"""
    if len(argv) >= 2:
        head = ' '.join(argv[:2 if argv[1].startswith('+') else 3])
        if head in heads:
            _, fields, switches = lark_tools.commands()[head]
            flags = '、'.join('--' + flag for flag in [*fields, *switches][:24])
            return f'{head} 的参数无效或包含受限值。支持的参数为 {flags or "无可选参数"}。请勿传身份、凭据或文件路径。'
    return '该命令不在本次可用范围。请用已开放业务域的 --help 核对命令和参数。'


def suggested(approved, goal):
    return ['lark-' + name for name, pattern in _HINTS.items()
            if 'lark-' + name in approved and re.search(pattern, goal, re.IGNORECASE)]


def resolve(skill, approved, args):
    """按命令选择已批准的入口。工作流不能按域授权整个服务。"""
    if skill != 'lark-shared':
        candidates = [skill]
    else:
        candidates = sorted((k for k in approved if k.startswith('lark-')),
                            key=lambda k: (k != 'lark-' + args[0], k in lark_tools.WORKFLOWS, k))
    for key in candidates:
        if key in approved and lark_tools.permits(key, args):
            return key
    fail('本次技能没有开放这条业务命令。请按已开放的技能范围操作，不得借其他命令绕过。')


def normalize(argv, domains):
    """只转换明确、无歧义的别名。绝不把 auth 或原始命令交给运行时。"""
    if type(argv) is not list or not argv or not all(type(v) is str and v for v in argv):
        fail('lark_cli 需要 argv 字符串数组，每个参数独立一项，不能提交整段命令。')
    if argv[0] == 'lark-cli':
        argv = argv[1:]
    if argv in (['whoami'], ['whoami', '--json'], ['auth', 'status'], ['auth', 'status', '--json']):
        if 'contact' not in domains:
            fail('当前技能范围不能查询身份。若只发给本人，消息技能可直接用 --user-id me。')
        return ['contact', '+get-user']
    if len(argv) < 2:
        fail('命令不完整，请先查看已开放业务域的 --help。')
    if argv[0] in {'auth', 'config', 'api', 'plugin', 'profile', 'whoami'}:
        fail('账号由服务端管理，禁止直接调用认证、配置或原始 API。查询本人请用已开放的 contact +get-user。')
    # 仅去掉末尾各一次的默认选项，不在正文或嵌套 JSON 中做字符串替换。
    seen = set()
    while len(argv) >= 4 and argv[-2:] in (['--as', 'user'], ['--format', 'json']):
        if argv[-2] in seen:
            fail('不要重复指定身份或输出格式。')
        seen.add(argv[-2])
        argv = argv[:-2]
    return argv
