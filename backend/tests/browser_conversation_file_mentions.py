"""在真实聊天输入框检查 @ 的候选范围、草稿编辑和提交。"""
import re
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from playwright.sync_api import expect
from tests.browser_project_workspaces import isolated_http, workbench, workspace
from tests.test_ask_files import answer, excerpts, record
from tests.test_autonomous_tasks import get, reply, respond, work
from tests.test_chat_runs import configured, mocked
from tests.test_project_workspace_conversations import API, data, move
from tests.test_workbuddy_attachments import upload


def check_mention_hint(page, box):
    expect(box).to_have_attribute('placeholder', '今天帮你做些什么？@ 添加上下文，/ 调用技能')
    expect(page.get_by_role('button', name='引用文件', exact=True)).to_have_count(0)


def test_saved_chat_without_files_shows_only_empty_state(workbench, isolated_http):
    page, member = workbench
    chat = data(member.post(API + '/conversations', json={}))['id']
    root = f'{API}/conversations/{chat}'
    data(member.post(root + '/messages', json={'content': '只有一条文字记录'}))
    page.goto(isolated_http + '/chat/' + chat)
    box = page.get_by_role('textbox', name='输入内容', exact=True)
    box.fill('@')
    panel = page.locator('.file-mention-menu')
    expect(panel).to_have_text('当前对话中暂无文件')
    expect(panel.get_by_role('button')).to_have_count(0)

    file = upload(member, '现场记录.txt', b'notes')
    data(member.post(root + '/messages', json={'attachment_ids': [file['id']]}))
    box.press('Escape')
    box.fill('')
    # An unavailable API route must not be displayed as raw HTTP text or hide a real attachment as empty.
    url = re.compile(re.escape(root + '/reference-files') + r'\?')
    page.route(url, lambda route: route.fulfill(status=404, json={'error': {'code': 'HTTP_ERROR', 'message': 'Not Found'}}))
    box.fill('@')
    expect(panel.get_by_role('alert')).to_contain_text('文件列表暂时无法加载')
    expect(panel).not_to_contain_text('Not Found')
    page.unroute(url)
    panel.get_by_role('button', name='重试', exact=True).click()
    expect(panel.get_by_role('option')).to_contain_text('现场记录.txt')


def test_task_mentions_keep_text_and_send_selected_file(workbench, isolated_http, environment, owner_engine, monkeypatch):
    page, member = workbench
    _, _, _, chat = configured(environment, 'api')
    root = f'{API}/conversations/{chat}'
    original = data(member.post(API + '/files/chat-attachments', files={'file': ('测量原件.txt', b'original')}))
    unrelated = upload(member, '其他任务.txt', b'other')
    other_chat = data(member.post(API + '/conversations', json={}))['id']
    data(member.post(f'{API}/conversations/{other_chat}/messages', json={'attachment_ids': [unrelated['id']]}))
    data(member.post(root + '/messages', json={'attachment_ids': [original['id']]}))
    data(member.patch(root + '/mode', json={'chat_mode': 'plan'}))
    run = data(member.post(root + '/task-runs', json={'client_request_id': str(uuid4()),
               'content': '计算报告\nThe measured displacement was 29 mm.',
               'selection': {'kind': 'tool', 'key': 'save_markdown'}}))
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(work, owner_engine).result()
        result = get(member, run['id'])
        if result['status'] == 'waiting_tool':
            respond(member, result, 'allow_run')
            worker.submit(work, owner_engine).result()
            result = get(member, run['id'])
    assert result['status'] == 'completed'
    output_id, = result['state']['final_file_ids']
    data(member.patch(root + '/mode', json={'chat_mode': 'ask'}))
    page.goto(isolated_http + '/chat/' + chat)
    box = page.get_by_role('textbox', name='输入内容', exact=True)
    check_mention_hint(page, box)
    menu = page.get_by_role('listbox', name='可引用文件')
    box.fill('user@example.com')
    expect(menu).to_be_hidden()
    box.fill('请核对数值')
    box.evaluate("el => el.setSelectionRange(3,3)")
    page.keyboard.insert_text('@')
    expect(menu.get_by_role('option')).to_have_count(2)
    expect(menu).to_contain_text('测量原件.txt')
    expect(menu).to_contain_text('会话产物')
    expect(menu).not_to_contain_text('其他任务')
    first = box.get_attribute('aria-activedescendant')
    box.press('ArrowDown')
    assert box.get_attribute('aria-activedescendant') != first
    box.press('ArrowUp')
    page.keyboard.insert_text('计算')
    expect(menu.get_by_role('option')).to_have_count(1)
    box.press('Enter')
    expect(box).to_have_value('请核对数值')
    expect(page.locator('.draft-attachment')).to_contain_text('计算报告')
    assert box.evaluate('el => el.selectionStart') == 3
    box.fill('请核对数值@计算')
    menu.get_by_role('option', name=re.compile('计算报告')).click()
    expect(page.locator('.draft-attachment')).to_have_count(1)
    expect(box).to_have_value('请核对数值')
    def cite(request):
        part = next(p for p in excerpts(request) if '29 mm' in p['text'])
        return reply('位移为 29 mm。' + part['ref'])
    mocked(monkeypatch, cite)
    with page.expect_request(lambda r: r.method == 'POST' and r.url.endswith(root + '/runs')) as sent:
        page.get_by_role('button', name='基于文件提问', exact=True).click()
    assert sent.value.post_data_json['attachment_ids'] == [output_id]
    assert sent.value.post_data_json['content'] == '请核对数值'
    expect(page.get_by_role('region', name='附件依据')).to_be_visible(timeout=20000)
    assert any(m['run']['file_sources']['citations'][0]['file_id'] == output_id
               for m in data(member.get(root + '/messages'))['items'] if (m.get('run') or {}).get('file_sources'))


def test_space_mentions_resolve_nested_names_and_draft_scope(workbench, isolated_http, environment, monkeypatch):
    page, member = workbench
    _, _, _, chat = configured(environment, 'api')
    space_a, space_b = workspace(member, '测量 A'), workspace(member, '测量 B')
    doc = upload(member, '实测.pdf', record('Field reading was 29 mm.'))
    entries = f'{API}/workspaces/{space_a}/entries'
    folder = data(member.post(entries, json={'kind': 'folder', 'name': '现场记录 A'}))
    entry = data(member.post(entries, json={'kind': 'file', 'parent_id': folder['id'], 'file_id': doc['id']}))
    data(member.post(f'{API}/workspaces/{space_b}/entries', json={'kind': 'file', 'file_id': doc['id'], 'name': 'B空间.pdf'}))
    page.reload()  # 首页在测试模型创建前已加载，重新读取默认模型。
    menu = page.get_by_role('listbox', name='可引用文件')
    box = page.get_by_role('textbox', name='输入内容', exact=True)
    check_mention_hint(page, box)
    box.fill('@')
    expect(page.get_by_text('当前对话中暂无文件', exact=True)).to_be_visible()
    for title, found in [('测量 B', 'B空间.pdf'), ('测量 A', '实测.pdf')]:
        box.press('Escape')
        box.fill('')
        page.locator('.ws-trigger').click()
        page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name=title, exact=True).click()
        expect(page.locator('.ws-trigger')).to_contain_text(title)
        box.fill('@')
        expect(menu.get_by_role('option')).to_have_count(1)
        expect(menu).to_contain_text(found)
    data(move(member, chat, space_a, 0))
    page.goto(isolated_http + '/chat/' + chat)
    box.fill('请检查@现场记录 A')
    menu.get_by_role('option', name=re.compile('实测.pdf.*现场')).click()
    expect(box).to_have_value('请检查')
    mocked(monkeypatch, answer)
    with page.expect_request(lambda r: r.method == 'POST' and r.url.endswith('/runs')) as sent:
        page.get_by_role('button', name='基于文件提问', exact=True).click()
    assert sent.value.post_data_json['attachment_entry_ids'] == {doc['id']: entry['id']}
    expect(page.get_by_role('region', name='附件依据')).to_be_visible(timeout=20000)


def test_switch_space_while_suggestions_load(workbench):
    page, member = workbench
    old, new = workspace(member, '原空间'), workspace(member, '目标空间')
    doc = upload(member, '材料.txt', b'content')
    for space_id, name in [(old, '原空间材料'), (new, '目标空间材料')]:
        data(member.post(f'{API}/workspaces/{space_id}/entries',
                         json={'kind': 'file', 'file_id': doc['id'], 'name': name}))
    box = page.get_by_role('textbox', name='输入内容', exact=True)
    menu = page.get_by_role('listbox', name='可引用文件')
    page.locator('.ws-trigger').click()
    picker = page.get_by_role('dialog', name='选择工作空间')
    picker.get_by_role('button', name='原空间', exact=True).click()
    expect(page.locator('.ws-trigger')).to_contain_text('原空间')
    # Deliver the real old listing late, even after the client aborts its fetch.
    page.evaluate("""([url, listing]) => {
        const fetchOriginal = window.fetch.bind(window)
        window.fetch = (input, init) => String(input).includes(url)
          ? new Promise(resolve => { window.deliverOldListing = () => resolve(Response.json(listing)) })
          : fetchOriginal(input, init)
    }""", [f'/workspaces/{old}/reference-files?', data(member.get(f'{API}/workspaces/{old}/reference-files'))])
    box.fill('@')
    page.wait_for_function("typeof window.deliverOldListing === 'function'")
    page.locator('.ws-trigger').click()
    picker.get_by_role('button', name='目标空间', exact=True).click()
    expect(page.locator('.ws-trigger')).to_contain_text('目标空间')
    expect(menu).to_be_hidden()
    box.fill('请读取材料')
    box.evaluate('el => el.setSelectionRange(3,3)')
    page.keyboard.insert_text('@')
    expect(menu.get_by_role('option')).to_have_count(1)
    page.evaluate('window.deliverOldListing()')
    expect(menu.get_by_role('option')).to_have_text(re.compile('目标空间材料'))
    box.press('Enter')
    expect(box).to_have_value('请读取材料')
    expect(page.locator('.draft-attachment')).to_contain_text('目标空间材料')
