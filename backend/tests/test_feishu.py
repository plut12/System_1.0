"""飞书协议回归。DNS、网络及用户身份均由本地夹具替代。"""

import json
from datetime import datetime
from uuid import uuid4

import pytest
from app.integrations import feishu
from app.integrations import work_apps as apps

from tests.test_work_apps import body, credential, fails, transport

__all__ = ['credential', 'transport']

CALENDAR = 'feishu.cn_primary@group.calendar.feishu.cn'
BASE = 'https://tenant.feishu.cn/base/abcdefgh?table=tblExample'
SHEET = 'https://tenant.feishu.cn/sheets/abcdefgh?sheet=Q7PlXT'
WIKI = 'https://tenant.feishu.cn/wiki/abcdefgh'
DRIVE = 'https://tenant.feishu.cn/drive/folder/folder123'


def reply(**data):
    return body({'code': 0, 'data': data})


def epoch(stamp):
    return int(datetime.fromisoformat(stamp + '+08:00').timestamp())


def test_calendar_instances_in_shanghai(transport, credential):
    def calendar(request):
        assert request.url.path == '/open-apis/calendar/v4/calendars/primary'
        assert request.method == 'POST' and json.loads(request.content) == {}
        return reply(calendars=[{'calendar': {'calendar_id': CALENDAR}}])

    def instances(request):
        assert request.url.path == f'/open-apis/calendar/v4/calendars/{CALENDAR}/events/instance_view'
        assert request.headers['host'] == 'open.feishu.cn' and request.method == 'GET'
        assert dict(request.url.params) == {
            'start_time': str(epoch('2026-12-14T00:00')),
            'end_time': str(epoch('2026-12-15T00:00')),
        }

        def timed(start, end, title):
            return {
                'summary': title,
                'start_time': {'timestamp': str(epoch(start)), 'timezone': 'America/New_York'},
                'end_time': {'timestamp': str(epoch(end))},
                'location': {'name': '东会议室'},
                'description': '不输出会议正文',
            }

        return reply(
            items=[
                timed('2026-12-14T14:15', '2026-12-14T15:30', '组会'),
                timed('2026-12-13T23:15', '2026-12-14T01:00', '跨日'),
                timed('2026-12-15T00:00', '2026-12-15T01:00', '区间外'),
                {'summary': '撤销', 'status': 'cancelled'},
                {'summary': '值班', 'start_time': {'date': '2026-12-14'}, 'end_time': {'date': '2026-12-15'}},
            ]
        )

    transport.extend([calendar, instances])
    result = feishu.read(credential, 'read_calendar', '2026-12-14')
    assert result['text'].splitlines() == [
        '全天  值班',
        '2026-12-13 23:15–2026-12-14 01:00  跨日（东会议室）',
        '14:15–15:30  组会（东会议室）',
    ]
    assert '北京时间' in result['title'] and '2026-12-14' in result['source'] and not result['truncated']


def test_empty_calendar_and_untrusted_calendar_id(transport, credential):
    for ident in ('../other', CALENDAR + '?argument=1', CALENDAR + '/other'):
        transport.append(reply(calendars=[{'calendar': {'calendar_id': ident}}]))
        fails('invalid', feishu.read, credential, 'read_calendar', '2026-12-14')
    transport.extend([reply(calendars=[{'calendar': {'calendar_id': CALENDAR}}]), reply(items=[])])
    assert '没有日程' in feishu.read(credential, 'read_calendar', '2026-12-14')['text']


def test_restricted_url_exceptions():
    sheet = '/sheets/v2/spreadsheets/abcdefgh/values/Q7PlXT!A1:T100'
    calendar = f'/calendar/v4/calendars/{CALENDAR}/events/instance_view'
    for path in (sheet, calendar):
        assert apps._url(apps.FEISHU + path).netloc == 'open.feishu.cn'
        fails('invalid', apps._url, 'https://tenant.feishu.cn/open-apis' + path)
        fails('invalid', apps._url, apps.FEISHU + path + '/other')
    fails('invalid', apps._url, apps.FEISHU + sheet.replace('A1:T100', 'A1:T101'))
    fails('invalid', apps._url, apps.FEISHU + calendar.replace('@group', '@other'))


def test_my_tasks(transport, credential):
    def tasks(request):
        assert request.url.path == '/open-apis/task/v2/tasks' and request.method == 'GET'
        assert dict(request.url.params) == {'type': 'my_tasks', 'completed': 'false', 'page_size': '100'}
        return reply(
            items=[
                {'summary': '提交汇报', 'due': {'timestamp': str(epoch('2026-12-14T10:00') * 1000)}},
                {'summary': '已做过', 'status': 'done'},
            ],
            has_more=True,
        )

    transport.append(tasks)
    result = feishu.read(credential, 'read_tasks', 'mine')
    assert result['text'] == '提交汇报（截止 2026-12-14 10:00）' and result['truncated']


def test_wiki_docx_only(transport, credential):
    def node(request):
        assert request.url.path == '/open-apis/wiki/v2/spaces/get_node'
        assert dict(request.url.params) == {'token': 'abcdefgh'}
        return reply(node={'obj_type': 'docx', 'obj_token': '12345678', 'node_token': 'abcdefgh'})

    def document(request):
        assert request.url.path == '/open-apis/docx/v1/documents/12345678'
        return reply(document={'document_id': '12345678', 'title': '规范'})

    transport.extend([node, document, reply(content='文档正文')])
    result = feishu.read(credential, 'read_wiki', WIKI + '?from=share')
    assert result == {'title': '规范', 'source': WIKI, 'text': '文档正文', 'truncated': False}
    for obj_type, token, ident in (
        ('sheet', 'abcdefgh', '12345678'),
        ('docx', 'other', '12345678'),
        ('docx', 'abcdefgh', '../other'),
    ):
        transport.append(reply(node={'obj_type': obj_type, 'node_token': token, 'obj_token': ident}))
        fails('invalid', feishu.read, credential, 'read_wiki', WIKI)


def test_bounded_sheet(transport, credential):
    def cells(request):
        assert request.url.path == '/open-apis/sheets/v2/spreadsheets/abcdefgh/values/Q7PlXT!A1:T100'
        assert request.url.params['valueRenderOption'] == 'ToString'
        block = {'range': 'Q7PlXT!A1:B2', 'values': [['姓名', '数量'], ['甲', 2]]}
        return reply(spreadsheetToken='abcdefgh', valueRange=block)

    transport.append(cells)
    result = feishu.read(credential, 'read_sheet', SHEET)
    assert result['source'] == SHEET and result['text'].splitlines() == ['["姓名", "数量"]', '["甲", 2]']
    for token, label in (
        ('abcdefgh', 'Q7PlXT!A1:Z200'),
        ('abcdefgh', 'other!A1:T100'),
        ('other', 'Q7PlXT!A1:T100'),
    ):
        transport.append(reply(spreadsheetToken=token, valueRange={'range': label, 'values': [['越界']]}))
        fails('invalid', feishu.read, credential, 'read_sheet', SHEET)


@pytest.mark.parametrize(
    'action,resource',
    [
        ('read_calendar', 'today'),
        ('read_calendar', '2026-02-29'),
        ('read_calendar', '20261214'),
        ('read_calendar', '9999-12-31'),
        ('read_tasks', 'all'),
        ('read_sheet', SHEET + '&sheet=other'),
        ('read_sheet', SHEET + '%2Fother'),
        ('read_sheet', SHEET.replace('.feishu.cn', '.feishu.cn.fake.org')),
        ('read_wiki', WIKI.replace('https://', 'http://')),
        ('read_wiki', WIKI.replace('/wiki/', '/base/')),
        ('read_document', WIKI),
        ('send_self', WIKI),
    ],
)
def test_reject_out_of_scope_read(credential, action, resource):
    fails('invalid', feishu.read, credential, action, resource)


def test_send_text_only_to_current_user(transport, credential, caplog):
    message = '消息正文\n第二行 "测试"'
    ident = str(uuid4())

    def me(request):
        assert request.url.path == '/open-apis/authen/v1/user_info'
        assert request.method == 'GET' and not request.url.query
        return reply(open_id='ou_self')

    def send(request):
        assert request.url.path == '/open-apis/im/v1/messages' and request.method == 'POST'
        assert dict(request.url.params) == {'receive_id_type': 'open_id'}
        payload = json.loads(request.content)
        assert json.loads(payload.pop('content')) == {'text': message}
        assert payload == {'receive_id': 'ou_self', 'msg_type': 'text', 'uuid': ident}
        return reply(message_id='om_local')

    transport.extend([me, send])
    assert feishu.write(credential, 'send_self', 'self', message, ident) == {'receipt': 'om_local'}
    assert all(value not in caplog.text for value in (credential, 'ou_self', '消息正文'))
    transport.append(reply(open_id='oc_elsewhere'))
    fails('invalid', feishu.write, credential, 'send_self', 'self', message, ident)


@pytest.mark.parametrize('view', ['', '&view=vewExample'])
def test_append_single_record_idempotency(transport, credential, view):
    target = BASE + view
    content = '{ "进度":3.5, "标记":false, "名称":"任务" }'
    ident = str(uuid4())

    def create(request):
        assert request.url.path == '/open-apis/bitable/v1/apps/abcdefgh/tables/tblExample/records'
        assert request.method == 'POST' and dict(request.url.params) == {'client_token': ident}
        assert json.loads(request.content) == {'fields': json.loads(content)}
        return reply(record={'record_id': 'recExample'})

    assert feishu.normalize_write('append_record', target, content) == (target, content)
    transport.append(create)
    assert feishu.write(credential, 'append_record', target, content, ident) == {'receipt': 'recExample'}


@pytest.mark.parametrize(
    'content',
    [
        '{}',
        '[]',
        '{"k":null}',
        '{"x":NaN}',
        '{"x":-Infinity}',
        '{"x":1e309}',
        '{" ":1}',
        '{"x":[]}',
        '{"k":1,"k":2}',
        '{"fields":{"x":1}}',
        '{"k":"\\u0000"}',
        '{"k":"\\ud800"}',
        'x' * 16001,
        json.dumps({str(i): i for i in range(101)}),
    ],
)
def test_invalid_record(credential, content):
    fails('invalid', feishu.normalize_write, 'append_record', BASE, content)
    fails('invalid', feishu.write, credential, 'append_record', BASE, content, str(uuid4()))


@pytest.mark.parametrize(
    'action,target',
    [
        ('send_self', 'ou_someone'),
        ('send_self', 'self '),
        ('send_group', 'self'),
        ('append_record', BASE + '&table=tblOther'),
        ('append_record', BASE + '&view=invalid/extra'),
        ('append_record', BASE.replace('.feishu.cn', '.feishu.cn@fake.org')),
        ('append_record', BASE.replace('tblExample', 'tblExample%2Fother')),
        ('append_record', BASE.replace('table=', 'view=')),
        ('append_record', BASE + '&other=true'),
    ],
)
def test_invalid_write_target(credential, action, target):
    fails('invalid', feishu.write, credential, action, target, '{"k":true}', str(uuid4()))


def test_unknown_write_never_retried(credential, transport, caplog):
    for response in [
        reply(record={}),
        body({'code': 1255006, 'msg': credential}),
        body({}, status=503),
        reply(record={'record_id': 'rec' + credential}),
    ]:
        transport.append(response)
        fails('unknown', feishu.write, credential, 'append_record', BASE, '{"k":3}', str(uuid4()))
    transport.extend([reply(open_id='ou_self'), reply(message_id='not-an-id')])
    fails('unknown', feishu.write, credential, 'send_self', 'self', '消息', str(uuid4()))
    assert credential not in caplog.text


def test_reject_credential_echo_and_bad_idempotency_key(credential, transport):
    fails('invalid', feishu.write, credential, 'send_self', 'self', credential, str(uuid4()))
    fails('invalid', feishu.write, credential, 'send_self', 'self', '内容', 'bad-id')
    transport.append(reply(items=[{'summary': credential}]))
    fails('invalid', feishu.read, credential, 'read_tasks', 'mine')
    transport.append(body({'code': 99991668}))
    fails('expired', feishu.read, credential, 'read_tasks', 'mine')


def test_drive_is_one_folder_only(credential, transport):
    def folder(request):
        assert request.method == 'GET' and request.url.path == '/open-apis/drive/v1/files'
        assert dict(request.url.params) == {
            'folder_token': 'folder123',
            'page_size': '50',
            'order_by': 'EditedTime',
            'direction': 'DESC',
        }
        return reply(
            files=[
                {'parent_token': 'folder123', 'name': '技术规范', 'type': 'docx', 'url': 'hidden'},
                {'parent_token': 'folder123', 'name': '参考资料', 'type': 'folder', 'token': 'hidden'},
            ],
            has_more=True,
        )

    transport.append(folder)
    result = feishu.read(credential, 'read_drive', DRIVE + '?from=share#section')
    assert result['source'] == DRIVE and result['truncated']
    assert result['text'].splitlines() == ['[新版文档] 技术规范', '[文件夹] 参考资料']
    transport.append(reply(files=[{'parent_token': 'other', 'name': '其他文件夹', 'type': 'docx'}]))
    fails('invalid', feishu.read, credential, 'read_drive', DRIVE)
    transport.append(reply(files=[{'name': '文件', 'type': 'file'}] * 51))
    fails('invalid', feishu.read, credential, 'read_drive', DRIVE)


def test_meeting_metadata_only(credential, transport):
    ident = '6931234567876543210'

    def meeting(request):
        assert request.method == 'GET' and request.url.path == '/open-apis/vc/v1/meetings/' + ident
        assert dict(request.url.params) == {'with_participants': 'false', 'query_mode': '0'}
        private = str(uuid4())
        return reply(
            meeting={
                'id': ident,
                'status': 2,
                'topic': '周会 ' + private + ' https://example.org/join',
                'password': private,
                'url': 'https://example.org/join',
                'host_user': {'id': 'private'},
                'participants': [{'id': 'private'}],
                'meeting_no': 'private',
                'start_time': str(epoch('2026-12-14T14:15')),
                'end_time': '0',
            }
        )

    transport.append(meeting)
    result = feishu.read(credential, 'read_meeting', ident)
    assert result['text'].splitlines() == [
        '主题　周会 [已隐藏] [链接已隐藏]',
        '状态　进行中',
        '开始　2026-12-14 14:15',
    ]
    transport.append(reply(meeting={'id': '123', 'topic': '错误会议', 'status': 3}))
    fails('invalid', feishu.read, credential, 'read_meeting', ident)


def test_inbox_only_subjects_bounded_calls_and_deadline(credential, transport, monkeypatch):
    requests = []
    send = apps._request

    def request(url, **kwargs):
        requests.append(kwargs['deadline'])
        return send(url, **kwargs)

    monkeypatch.setattr(apps, '_request', request)
    ids = ['abc+ef==', 'message2_', 'message3', 'message4', 'message5']

    def inbox(req):
        assert req.method == 'GET' and req.url.path == '/open-apis/mail/v1/user_mailboxes/me/messages'
        assert dict(req.url.params) == {'folder_id': 'INBOX', 'page_size': '5'}
        return reply(items=ids, has_more=True)

    def metadata(req):
        i = len(requests) - 2
        assert (
            req.method == 'GET' and req.url.path == '/open-apis/mail/v1/user_mailboxes/me/messages/' + ids[i]
        )
        assert dict(req.url.params) == {'format': 'metadata'}
        return reply(
            message={
                'message_id': ids[i],
                'subject': '标题' + str(i),
                'folder_id': 'INBOX',
                'body_plain_text': '正文',
                'head_from': {'mail_address': 'hidden@example.org'},
                'is_read': False,
            }
        )

    transport.extend([inbox] + [metadata] * 5)
    result = feishu.read(credential, 'read_mail', 'inbox')
    assert result['text'].splitlines() == [f'{n + 1}. 标题{n}' for n in range(5)]
    assert result['truncated'] and len(requests) == 6 and len(set(requests)) == 1
    assert '正文' not in str(result) and 'hidden' not in str(result) and ids[0] not in str(result)
    for base in ('https://tenant.feishu.cn/open-apis', apps.FEISHU + '/malformed'):
        fails('invalid', apps._url, base + feishu.INBOX + '/' + ids[0])


def test_mail_does_not_follow_untrusted_paths_or_wrong_ids(credential, transport):
    for items in (['../me'], ['abc?format=full'], ['a'] * 6, ['a', 'a'], ['a/b'], ['a%2Fb']):
        transport.append(reply(items=items))
        fails('invalid', feishu.read, credential, 'read_mail', 'inbox')
    for ident, folder in (('m2', 'INBOX'), ('m1', 'SENT')):
        transport.extend(
            [
                reply(items=['m1']),
                reply(message={'message_id': ident, 'folder_id': folder, 'subject': '其他邮件'}),
            ]
        )
        fails('invalid', feishu.read, credential, 'read_mail', 'inbox')
    transport.extend([reply(items=['m1']), reply(message={'message_id': 'm1'})])
    fails('denied', feishu.read, credential, 'read_mail', 'inbox')


def test_mail_timeout_stops_before_next_request(credential, transport, monkeypatch):
    from types import SimpleNamespace

    clock = iter([0, 21])
    monkeypatch.setattr(feishu, 'time', SimpleNamespace(monotonic=lambda: next(clock)))
    calls = []

    def request(url, **kwargs):
        calls.append(url)
        return {'code': 0, 'data': {'items': ['m1']}}, None

    monkeypatch.setattr(apps, '_request', request)
    fails('unavailable', feishu.read, credential, 'read_mail', 'inbox')
    assert calls == [apps.FEISHU + feishu.INBOX]


def test_contact_returns_only_visible_names(credential, transport):
    def search(req):
        assert req.method == 'POST' and req.url.path == '/open-apis/contact/v3/users/search'
        assert dict(req.url.params) == {'page_size': '10'}
        assert json.loads(req.content) == {'query': '张', 'filter': {'exclude_outer_contact': True}}
        return reply(
            items=[
                {
                    'id': 'private',
                    'display_info': 'private',
                    'meta_data': {
                        'i18n_names': {'en_us': 'Alice', 'zh_cn': '张三'},
                        'mail_address': 'hidden@example.org',
                        'description': 'private',
                        'chat_id': 'private',
                    },
                },
                {'meta_data': {'i18n_names': {'en_us': 'Bob Zhang'}}},
                {'meta_data': {'is_cross_tenant': True, 'i18n_names': {'zh_cn': '外部联系人'}}},
                {'meta_data': {'i18n_names': {'zh_cn': 'hidden@example.org'}}, 'display_info': 'private'},
                {'meta_data': {}, 'display_info': 'private'},
            ],
            has_more=True,
        )

    transport.append(search)
    result = feishu.read(credential, 'search_contact', ' 张 ')
    assert result['text'] == '张三\nBob Zhang' and result['truncated']
    assert 'private' not in str(result) and 'hidden' not in str(result)


@pytest.mark.parametrize(
    'action,resource',
    [
        ('read_drive', 'https://tenant.feishu.cn/drive/'),
        ('read_drive', DRIVE.replace('/folder/', '/file/')),
        ('read_drive', DRIVE + '/other'),
        ('read_meeting', '1/2'),
        ('read_meeting', '0'),
        ('read_meeting', '1' * 21),
        ('read_mail', 'SENT'),
        ('read_mail', 'other@example.org'),
        ('search_contact', '张' * 51),
        ('search_contact', ' '),
        ('search_contact', '1234567'),
        ('search_contact', 'user@example.org'),
        ('search_contact', 'Alice\nBob'),
    ],
)
def test_reject_invalid_resource_before_network(credential, action, resource):
    fails('invalid', feishu.read, credential, action, resource)
