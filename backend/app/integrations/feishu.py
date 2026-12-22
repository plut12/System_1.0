"""飞书用户身份 API。链接只用于提取资源标识，所有请求都发往固定开放平台。"""

import json
import math
import re
import time
from datetime import date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from app.integrations import work_apps as apps
from app.integrations.work_apps import AdapterError, _check

SCOPES = {
    'read_document': ('docx:document:readonly',),
    'read_calendar': ('calendar:calendar:read', 'calendar:calendar.event:read'),
    'read_tasks': ('task:task:read',),
    'read_wiki': ('wiki:node:read', 'docx:document:readonly'),
    'read_sheet': ('sheets:spreadsheet:readonly',),
    'read_drive': ('space:document:retrieve',),
    'read_meeting': ('vc:meeting.meetingevent:read',),
    'read_mail': ('mail:user_mailbox.message:readonly', 'mail:user_mailbox.message.subject:read'),
    'search_contact': ('contact:user:search',),
    'send_self': ('im:message', 'im:message.send_as_user'),
    'append_record': ('base:record:create',),
}


def missing_send_scopes(identity):
    """Both grants are required when the CLI sends as the connected user."""
    granted = identity.get('granted_scopes') or []
    return [scope for scope in SCOPES['send_self'] if scope not in granted]


ACTIONS = [
    {'key': key, 'name': name, 'effect': effect, 'audience': audience}
    for key, name, effect, audience in (
        ('read_document', '读取指定文档', 'read', '仅链接指向的新版云文档'),
        ('read_calendar', '查看日程', 'read', '本人主日历指定一天的日程，按北京时间显示'),
        ('read_tasks', '查看待办', 'read', '本人负责的未完成任务，最多 100 条'),
        ('read_wiki', '读取知识库文档', 'read', '仅指定知识库节点中的新版云文档'),
        ('read_sheet', '读取电子表格', 'read', '仅指定工作表的 A1:T100 区域'),
        ('read_drive', '查看云空间文件夹', 'read', '仅指定文件夹的前 50 项，不读取文件内容或子目录'),
        ('read_meeting', '查看会议详情', 'read', '本人近 90 天内指定会议的主题、状态和时间'),
        ('read_mail', '查看收件箱邮件标题', 'read', '仅本人收件箱前 5 封邮件的标题，不读取正文'),
        ('search_contact', '按姓名搜索通讯录', 'read', '仅组织内匹配的姓名，最多 10 项'),
        ('send_self', '给自己发送消息', 'send', '仅发给当前飞书账号本人'),
        (
            'append_record',
            '在多维表格中追加记录',
            'create',
            '在链接指定的数据表新增一行，表内有权限的成员可见',
        ),
    )
]

SHANGHAI = ZoneInfo('Asia/Shanghai')
TOKEN = r'[a-zA-Z0-9]{8,80}'
SHEET = r'[a-zA-Z0-9_-]{1,32}'
CALENDAR = r'[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,127}(?:@group\.calendar\.(?:feishu\.cn|larksuite\.com))?'
MAIL_ID = r'[A-Za-z0-9_+-]{1,256}={0,2}'
INBOX = '/mail/v1/user_mailboxes/me/messages'
# 日历 ID、工作表区域和邮件 ID 中的特殊字符只允许出现在对应的 API 路径。
API_PATHS = re.compile(
    rf'/open-apis/(?:calendar/v4/calendars/{CALENDAR}/events/instance_view'
    rf'|sheets/v2/spreadsheets/{TOKEN}/values/{SHEET}!A1:T100|mail/v1/user_mailboxes/me/messages/{MAIL_ID})'
)
TABLE = re.compile(r'table=(tbl[a-zA-Z0-9]{1,64})(?:&view=[a-zA-Z0-9]{1,64})?')
INVALID_TEXT = re.compile(r'[\x00\ud800-\udfff]')


def _api(path, credential, **kwargs):
    from app.integrations import lark_runtime

    if lark_runtime.is_profile(credential):
        # Only the fixed adapter paths above may use 'api'. Agent calls use typed commands.
        body = kwargs.get('body')
        args = ['api', 'POST' if body is not None else 'GET', '/open-apis' + path, '--as', 'user']
        for flag, value in (('--params', kwargs.get('params')), ('--data', body)):
            if value is not None:
                args.extend([flag, json.dumps(value, ensure_ascii=False, separators=(',', ':'))])
        write = path == '/im/v1/messages' or path.endswith('/records')
        deadline = {'deadline': kwargs['deadline']} if 'deadline' in kwargs else {}
        result = lark_runtime.run(credential, args, write=write, **deadline)
        _check(result.get('ok') is True and isinstance(result.get('data'), dict), 'denied')
        return result['data']
    reply, _ = apps._request(apps.FEISHU + path, credential=credential, **kwargs)
    code = reply.get('code')
    _check(type(code) is int)
    if code in (99991663, 99991668, 99991677):
        raise AdapterError('expired')
    _check(code == 0, 'denied')
    _check(isinstance(reply.get('data'), dict))
    return reply['data']


def _link(resource, kind):
    link, _, query = resource.partition('?')
    parts = apps._url(link)
    _check(parts.netloc.endswith('.feishu.cn') and re.fullmatch(rf'/{kind}/{TOKEN}', parts.path))
    return parts.path.rsplit('/', 1)[1], query


def _day(value):
    _check(isinstance(value, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value))
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise AdapterError('invalid') from None


def normalize_resource(action: str, resource: str) -> str:
    _check(isinstance(resource, str) and 0 < len(resource) <= 2048)
    if action == 'read_calendar':
        _check(_day(resource) != date.max)
    elif action == 'read_tasks':
        _check(resource == 'mine')
    elif action == 'read_mail':
        _check(resource == 'inbox')
    elif action == 'read_meeting':
        _check(re.fullmatch(r'[1-9][0-9]{0,19}', resource))
    elif action == 'search_contact':
        # 飞书通讯录搜索的 query 上限为 50 个字符。只允许姓名，不按邮箱、ID 或手机号检索。
        resource = apps._short(resource, 50)
        _check(
            any(ch.isalpha() for ch in resource) and all(ch.isalpha() or ch in " ·.-'’" for ch in resource)
        )
    elif action == 'read_sheet':
        _, query = _link(resource, 'sheets')
        _check(re.fullmatch(rf'sheet={SHEET}', query))
    else:
        kinds = {'read_document': 'docx', 'read_wiki': 'wiki', 'read_drive': 'drive/folder'}
        _check(action in kinds)
        resource = resource.split('#', 1)[0].split('?', 1)[0].removesuffix('/')
        _link(resource, kinds[action])
    return resource


def _document(credential, action, resource):
    ident = resource.rsplit('/', 1)[1]
    if action == 'read_wiki':
        node = _api('/wiki/v2/spaces/get_node', credential, params={'token': ident}).get('node')
        _check(isinstance(node, dict) and node.get('node_token') == ident and node.get('obj_type') == 'docx')
        ident = node.get('obj_token')
        _check(isinstance(ident, str) and re.fullmatch(TOKEN, ident))
    path = '/docx/v1/documents/' + ident
    doc = _api(path, credential).get('document')
    _check(isinstance(doc, dict) and doc.get('document_id') == ident)
    content = _api(path + '/raw_content', credential).get('content')
    return doc.get('title') or '飞书云文档', content, resource, False


def _timestamp(value, *, millis=False):
    _check(isinstance(value, str) and re.fullmatch(r'-?[0-9]{1,15}', value))
    try:
        return datetime.fromtimestamp(int(value) // (1000 if millis else 1), SHANGHAI)
    except (OverflowError, OSError, ValueError):
        raise AdapterError('invalid') from None


def _calendar(credential, resource):
    start = datetime.combine(_day(resource), datetime.min.time(), SHANGHAI)
    end = start + timedelta(days=1)
    calendars = _api('/calendar/v4/calendars/primary', credential, body={}).get('calendars')
    _check(isinstance(calendars, list) and len(calendars) == 1 and isinstance(calendars[0], dict))
    calendar = calendars[0].get('calendar')
    _check(isinstance(calendar, dict))
    ident = calendar.get('calendar_id')
    _check(isinstance(ident, str) and re.fullmatch(CALENDAR, ident))
    # instance_view 展开重复日程，普通 events 列表只返回规则，无法体现当日实际安排。
    data = _api(
        f'/calendar/v4/calendars/{ident}/events/instance_view',
        credential,
        params={'start_time': str(int(start.timestamp())), 'end_time': str(int(end.timestamp()))},
    )
    items = data.get('items')
    _check(isinstance(items, list) and len(items) <= 1000)
    events = []
    for event in items:
        _check(isinstance(event, dict))
        if event.get('status') == 'cancelled':
            continue
        a, b = event.get('start_time'), event.get('end_time')
        _check(isinstance(a, dict) and isinstance(b, dict))
        if a.get('date') and not a.get('timestamp'):
            first, last = _day(a['date']), _day(b.get('date'))
            _check(first <= last)
            if first > start.date() or (first < start.date() and last <= start.date()):
                continue
            when = '全天'
            sort_key = (0, start)
        else:
            first, last = _timestamp(a.get('timestamp')), _timestamp(b.get('timestamp'))
            _check(first <= last)
            if first >= end or last <= start:
                continue
            fmt = '%H:%M' if first.date() == last.date() else '%Y-%m-%d %H:%M'
            when = first.strftime(fmt) + '–' + last.strftime(fmt)
            sort_key = (1, first)
        summary = event.get('summary') or '未命名日程'
        location = event.get('location') or {}
        _check(isinstance(summary, str) and isinstance(location, dict))
        room = location.get('name') or ''
        _check(isinstance(room, str))
        text = f'{when}  {summary}' + (f'（{room}）' if room else '')
        events.append((sort_key, text))
    title = f'飞书日程 · {resource}（北京时间）'
    lines = [text for _, text in sorted(events)]
    truncated = len(items) >= 1000 or bool(data.get('has_more'))
    return title, '\n'.join(lines) or '当天没有日程。', '飞书主日历 · ' + resource, truncated


def _tasks(credential):
    data = _api(
        '/task/v2/tasks', credential, params={'type': 'my_tasks', 'completed': 'false', 'page_size': 100}
    )
    items = data.get('items')
    _check(isinstance(items, list) and len(items) <= 100)
    lines = []
    for item in items:
        _check(isinstance(item, dict))
        if item.get('status') == 'done':
            continue
        summary = item.get('summary')
        _check(isinstance(summary, str) and summary.strip())
        due = item.get('due')
        if due:
            _check(isinstance(due, dict))
            at = _timestamp(due.get('timestamp'), millis=True)
            deadline = at.strftime('%Y-%m-%d' if due.get('is_all_day') else '%Y-%m-%d %H:%M')
            summary += '（截止 ' + deadline + '）'
        lines.append(summary)
    return (
        '飞书待办（北京时间）',
        '\n'.join(lines) or '暂无待办。',
        '飞书任务 · 我负责的',
        bool(data.get('has_more')),
    )


def _sheet(credential, resource):
    token, query = _link(resource, 'sheets')
    sheet = query.removeprefix('sheet=')
    data = _api(
        f'/sheets/v2/spreadsheets/{token}/values/{sheet}!A1:T100',
        credential,
        params={'valueRenderOption': 'ToString', 'dateTimeRenderOption': 'FormattedString'},
    )
    block = data.get('valueRange')
    _check(data.get('spreadsheetToken') == token and isinstance(block, dict))
    values = block.get('values')
    if values is None and not block.get('range'):
        values = []
    _check(isinstance(values, list) and len(values) <= 100)
    if values or block.get('range'):
        label = block.get('range')
        _check(isinstance(label, str) and re.fullmatch(rf'{sheet}!A1:[A-T](?:[1-9][0-9]?|100)', label))
    rows = []
    for row in values:
        _check(isinstance(row, list) and len(row) <= 20)
        # ToString 只消费显示值，不将底层富文本中的链接、附件标识等传给模型。
        cells = [v if v is None or isinstance(v, (str, int, float)) else '[复杂单元格]' for v in row]
        rows.append(json.dumps(cells, ensure_ascii=False))
    return '飞书电子表格 · A1:T100', '\n'.join(rows) or '所选范围没有数据。', resource, False


def _drive(credential, resource):
    token = resource.rsplit('/', 1)[1]
    data = _api(
        '/drive/v1/files',
        credential,
        params={'folder_token': token, 'page_size': 50, 'order_by': 'EditedTime', 'direction': 'DESC'},
    )
    files = data.get('files')
    _check(isinstance(files, list) and len(files) <= 50)
    kinds = {
        'folder': '文件夹',
        'docx': '新版文档',
        'doc': '文档',
        'sheet': '电子表格',
        'bitable': '多维表格',
        'mindnote': '思维导图',
        'shortcut': '快捷方式',
        'slides': '幻灯片',
    }
    lines = []
    for item in files:
        _check(isinstance(item, dict) and item.get('parent_token', token) == token)
        name, kind = item.get('name'), item.get('type')
        _check(isinstance(name, str) and name.strip() and isinstance(kind, str))
        lines.append(f'[{kinds.get(kind, "文件")}] {name}')
    return (
        '飞书云空间文件夹 · 按编辑时间倒序',
        '\n'.join(lines) or '文件夹为空。',
        resource,
        bool(data.get('has_more')),
    )


def _meeting(credential, resource):
    data = _api(
        '/vc/v1/meetings/' + resource, credential, params={'with_participants': 'false', 'query_mode': 0}
    )
    meeting = data.get('meeting')
    _check(isinstance(meeting, dict) and meeting.get('id') == resource)
    status = meeting.get('status')
    states = {1: '呼叫中', 2: '进行中', 3: '已结束'}
    _check(type(status) is int and status in states)
    topic = meeting.get('topic') or '未命名会议'
    _check(isinstance(topic, str))
    # 即使会议主题重复了入会链接或口令，也不要把这些信息传给模型。
    password = meeting.get('password')
    if isinstance(password, str) and password:
        topic = topic.replace(password, '[已隐藏]')
    topic = re.sub(r'(?i)https?://\S+', '[链接已隐藏]', topic)
    lines = [f'主题　{topic}', f'状态　{states[status]}']
    for key, label in (('start_time', '开始'), ('end_time', '结束')):
        stamp = meeting.get(key)
        if stamp and stamp != '0':
            lines.append(f'{label}　{_timestamp(stamp):%Y-%m-%d %H:%M}')
    return '飞书会议（北京时间）', '\n'.join(lines), '飞书会议 · ' + resource, False


def _mail(credential):
    # 固定第一页，所有 GET 共用截止时间。只请求 metadata，不取正文或调用状态变更接口。
    deadline = time.monotonic() + 20
    data = _api(INBOX, credential, params={'folder_id': 'INBOX', 'page_size': 5}, deadline=deadline)
    items = data.get('items')
    _check(isinstance(items, list) and len(items) <= 5)
    ids = []
    for item in items:
        ident = item.get('message_id') or item.get('id') if isinstance(item, dict) else item
        _check(isinstance(ident, str) and re.fullmatch(MAIL_ID, ident) and ident not in ids)
        ids.append(ident)
    subjects = []
    for ident in ids:
        _check(time.monotonic() < deadline, 'unavailable')
        data_one = _api(f'{INBOX}/{ident}', credential, params={'format': 'metadata'}, deadline=deadline)
        message = data_one.get('message')
        _check(isinstance(message, dict) and message.get('message_id') == ident)
        _check(message.get('folder_id', 'INBOX') == 'INBOX')
        subject = message.get('subject')
        _check(isinstance(subject, str), 'denied')
        subjects.append(subject.strip() or '（无主题）')
    text = '\n'.join(f'{i}. {subject}' for i, subject in enumerate(subjects, start=1))
    return (
        '飞书收件箱 · 邮件标题',
        text or '收件箱为空。',
        '飞书邮箱 · 本人收件箱',
        bool(data.get('has_more')),
    )


def _contacts(credential, resource):
    data = _api(
        '/contact/v3/users/search',
        credential,
        params={'page_size': 10},
        body={'query': resource, 'filter': {'exclude_outer_contact': True}},
    )
    items = data.get('items')
    _check(isinstance(items, list) and len(items) <= 10)
    names = []
    for item in items:
        _check(isinstance(item, dict) and isinstance(item.get('meta_data'), dict))
        meta = item['meta_data']
        if meta.get('is_cross_tenant'):
            continue
        # display_info 可能混有联系方式、签名及匹配高亮，仅取结构化多语言姓名。
        localized = meta.get('i18n_names') or {}
        _check(isinstance(localized, dict))
        for locale in ('zh_cn', 'en_us', *sorted(localized)):
            name = localized.get(locale)
            if (
                isinstance(name, str)
                and name.strip()
                and name.isprintable()
                and not re.search(r'@|\d{7}', name)
            ):
                names.append(name.strip())
                break
    return (
        '飞书通讯录 · 组织内姓名',
        '\n'.join(names) or '没有匹配的可见姓名。',
        '飞书通讯录 · ' + resource,
        bool(data.get('has_more')),
    )


def read(credential: str, action: str, resource: str) -> dict:
    apps._credential(credential)
    resource = normalize_resource(action, resource)
    if action == 'read_calendar':
        result = _calendar(credential, resource)
    elif action == 'read_tasks':
        result = _tasks(credential)
    elif action == 'read_sheet':
        result = _sheet(credential, resource)
    elif action == 'read_drive':
        result = _drive(credential, resource)
    elif action == 'read_meeting':
        result = _meeting(credential, resource)
    elif action == 'read_mail':
        result = _mail(credential)
    elif action == 'search_contact':
        result = _contacts(credential, resource)
    else:
        result = _document(credential, action, resource)
    title, text, source, truncated = result
    _check(isinstance(title, str) and isinstance(text, str) and text.strip())
    _check(not INVALID_TEXT.search(title + text) and all(credential not in s for s in (title, text, source)))
    return {'title': title, 'text': text, 'source': source, 'truncated': truncated}


def _record_fields(content):
    fields = apps._json(content)  # 拒绝重复键，避免预览与实际写入的列不一致。
    _check(isinstance(fields, dict) and 1 <= len(fields) <= 100)
    for name, value in fields.items():
        _check(name.strip() and not INVALID_TEXT.search(name))
        if isinstance(value, str):
            _check(not INVALID_TEXT.search(value))
        elif isinstance(value, float):
            _check(math.isfinite(value))
        else:
            _check(isinstance(value, (int, bool)))
    return fields


def _write_payload(action: str, target: str, content: str):
    _check(isinstance(target, str) and 0 < len(target) <= 2048)
    _check(
        isinstance(content, str)
        and content.strip()
        and len(content) <= apps.MAX_TEXT
        and not INVALID_TEXT.search(content)
    )
    if action == 'send_self':
        _check(target == 'self')
        return {
            'msg_type': 'text',
            'content': json.dumps({'text': content}, ensure_ascii=False),
        }, '/im/v1/messages'
    _check(action == 'append_record')
    token, query = _link(target, 'base')
    match = TABLE.fullmatch(query)
    _check(match)
    # view 只标识打开链接时的视图，写入范围由表格及数据表共同决定。
    return {'fields': _record_fields(content)}, f'/bitable/v1/apps/{token}/tables/{match.group(1)}/records'


def normalize_write(action: str, target: str, content: str) -> tuple[str, str]:
    _write_payload(action, target, content)
    return target, content


def write(
    credential: str, action: str, target: str, content: str, request_id: str, *, expected_subject=None
) -> dict:
    apps._credential(credential)
    body, path = _write_payload(action, target, content)
    _check(credential not in target and credential not in content)
    _check(isinstance(request_id, str))
    try:
        ident = UUID(request_id)
    except ValueError:
        raise AdapterError('invalid') from None
    _check(ident.version == 4 and str(ident) == request_id)
    if action == 'send_self':
        recipient = _api('/authen/v1/user_info', credential).get('open_id')
        _check(
            isinstance(recipient, str)
            and re.fullmatch(r'ou_[a-zA-Z0-9_-]{1,128}', recipient)
            and credential not in recipient
        )
        _check(expected_subject is None or apps._digest(recipient) == expected_subject, 'expired')
        params = {'receive_id_type': 'open_id'}
        body.update(receive_id=recipient, uuid=request_id)
    else:
        params = {'client_token': request_id}
        _check(credential not in json.dumps(body, ensure_ascii=False))
    try:
        data = _api(path, credential, body=body, params=params)
        if action == 'send_self':
            receipt = data.get('message_id')
            _check(isinstance(receipt, str) and re.fullmatch(r'om_[a-zA-Z0-9_-]{1,125}', receipt))
        else:
            record = data.get('record')
            _check(isinstance(record, dict))
            receipt = record.get('record_id')
            _check(isinstance(receipt, str) and re.fullmatch(r'rec[a-zA-Z0-9_-]{1,125}', receipt))
        _check(credential not in receipt)
        return {'receipt': receipt}
    except AdapterError:
        # 服务端可能已提交，未获有效回执时不得自动重试。
        raise AdapterError('unknown') from None
