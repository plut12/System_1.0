"""从海工页面新建本机空间、打开目录，再直接引用放入其中的文件。"""
import re
from uuid import uuid4

from playwright.sync_api import expect
from tests.browser_project_workspaces import isolated_http, workbench
from tests.test_workspace_native_folder import API, desktop


def space_menu(page, name, *, right_click=False):
    sidebar = page.get_by_role('region', name='空间', exact=True)
    label = sidebar.get_by_role('button', name=name, exact=True)
    label.hover()
    if right_click:
        label.click(button='right')
    else:
        sidebar.get_by_role('button', name=f'{name} 的更多操作', exact=True).click()
    menu = page.get_by_role('menu', name=f'空间操作 {name}', exact=True)
    expect(menu.get_by_role('menuitem')).to_have_text(['打开文件夹', '重命名', '从列表中移除'])
    return menu


def test_workspace_heading_creates_without_moving_a_conversation_or_draft(desktop, workbench):
    page, client = workbench
    section = page.locator('.desktop-sidebar').get_by_role('region', name='空间', exact=True)
    heading = section.get_by_role('button', name=re.compile('^空间（'))
    add = section.get_by_role('button', name='新建工作空间', exact=True)
    dialog = page.get_by_role('dialog', name='新建工作空间')
    field = dialog.get_by_role('textbox', name='空间名称')
    submit = dialog.get_by_role('button', name='创建', exact=True)
    trigger = page.locator('.ws-trigger')

    def start():
        heading.hover()
        add.click()
        expect(field).to_be_focused()
        expect(field).to_have_value('')
        expect(submit).to_be_disabled()

    heading.click()
    start()
    expect(heading).to_have_attribute('aria-expanded', 'false')
    expect(dialog).to_contain_text(str(desktop.base))
    field.fill('取消创建')
    page.keyboard.press('Escape')
    expect(dialog).to_be_hidden()
    assert client.get(API).json()['total'] == 0
    start()
    field.fill('  海上平台  ')
    field.press('Enter')
    expect(dialog).to_be_hidden()
    expect(trigger).to_contain_text('海上平台')
    expect(heading).to_have_attribute('aria-expanded', 'true')
    expect(heading).to_contain_text('空间（1）')
    assert len(list(desktop.base.rglob('海上平台'))) == 1 and not desktop.opened
    first = client.get(API).json()['items'][0]
    assert first['conversation_count'] == 0
    page.locator('#chat-input').fill('首页草稿')
    start()
    field.fill('海上平台')
    submit.click()
    expect(dialog.get_by_role('alert')).to_be_visible()
    expect(field).to_have_value('海上平台')
    field.fill('后续验收')
    submit.click()
    expect(heading).to_contain_text('空间（2）')
    expect(trigger).to_contain_text('海上平台')
    expect(page.locator('#chat-input')).to_have_value('首页草稿')
    section.get_by_role('button', name='在 海上平台 新建会话').click()
    page.wait_for_url('**/chat/*')
    current = page.url
    expect(trigger).to_contain_text('海上平台')
    page.locator('#chat-input').fill('原会话草稿')
    start()
    field.fill('新项目')
    submit.click()
    expect(heading).to_contain_text('空间（3）')
    expect(page).to_have_url(current)
    expect(page.locator('#chat-input')).to_have_value('原会话草稿')
    expect(trigger).to_contain_text('海上平台')
    assert client.get('/api/v1/conversations/' + current.split('/')[-1]).json()['project_workspace_id'] == first['id']
    assert not desktop.opened


def test_named_space_sidebar_header_and_file_mention(desktop, workbench):
    page, client = workbench
    name = '海况现场'
    select = page.locator('.ws-trigger')
    select.click()
    page.get_by_role('button', name='新建工作空间').click()
    page.get_by_placeholder('例如：海上风机基础复核').fill(name)
    page.get_by_role('button', name='创建', exact=True).click()
    expect(select).to_contain_text(name)
    directory, = desktop.base.rglob(name)
    data = directory / '观测'
    data.mkdir()
    (data / '潮位.txt').write_bytes(b'tide level 1.29')
    (data / '波高.txt').write_bytes(b'wave height 2.1')

    sidebar = page.get_by_role('region', name='空间', exact=True)
    button_name = f'打开 {name} 的本地文件夹'
    def click_open(button):
        with page.expect_response(lambda r: r.url.endswith('/open-local-folder')) as reply:
            button.click()
        assert reply.value.json()['status'] == 'opened'

    open_menu = space_menu(page, name)
    expect(sidebar.get_by_role('button', name=name, exact=True)).to_have_attribute('title', str(directory))
    click_open(open_menu.get_by_role('menuitem', name='打开文件夹'))
    assert desktop.opened == [directory]
    sidebar.get_by_role('button', name=f'在 {name} 新建会话').click()
    click_open(page.locator('.conversation-header').get_by_role('button', name=button_name))
    assert desktop.opened == [directory, directory]
    assert not page.get_by_role('dialog').count()
    page.get_by_role('textbox', name='输入内容', exact=True).fill('@')
    box = page.get_by_role('listbox', name='可引用文件')
    expect(box.get_by_role('option', name=re.compile('波高.txt'))).to_be_visible()
    box.get_by_role('option', name=re.compile('潮位.txt')).click()
    expect(page.locator('.draft-attachment')).to_contain_text('潮位.txt')
    space = client.get(API, params={'q': name}).json()['items'][0]
    files = client.get(f"{API}/{space['id']}/entries", params={'q': '.txt'}).json()['items']
    assert [row['relative_path'] for row in files] == ['观测/潮位.txt']
    assert client.get(f"/api/v1/files/{files[0]['file_id']}/download").content == b'tide level 1.29'


def test_legacy_folder_choice_remembers_disk_location(desktop, workbench, tmp_path):
    page, client = workbench
    # Client uses the hosted request context, as did workspaces created before desktop support.
    response = client.post(API, json={'name': '历史项目', 'client_request_id': str(uuid4())})
    assert response.status_code == 201
    page.reload()
    space_menu(page, '历史项目').get_by_role('menuitem', name='打开文件夹').click()
    dialog = page.get_by_role('dialog', name='关联空间文件夹')
    expect(dialog).to_be_visible()
    original = tmp_path / '既有资料'
    original.mkdir()
    desktop.choices.append(original)
    with page.expect_response(lambda r: r.url.endswith('/open-local-folder')) as reply:
        dialog.get_by_role('button', name='关联已有文件夹').click()
    assert reply.value.json()['status'] == 'opened'
    expect(dialog).to_be_hidden()
    page.reload()
    with page.expect_response(lambda r: r.url.endswith('/open-local-folder')) as reply:
        space_menu(page, '历史项目', right_click=True).get_by_role('menuitem', name='打开文件夹').click()
    assert reply.value.json()['status'] == 'opened'
    assert desktop.opened == [original, original]


def test_pick_once_open_by_identity_rename_and_archive(desktop, workbench, tmp_path):
    page, client = workbench
    original = tmp_path / 'RAG'
    original.mkdir()
    file = original / '原件.txt'
    file.write_bytes(b'notes')
    desktop.choices.extend([None, original, original])
    trigger = page.locator('.ws-trigger')
    page.evaluate("""() => {
      window.browserPickerCalls = 0
      window.showDirectoryPicker = async () => { window.browserPickerCalls++; throw Error('wrong picker') }
    }""")

    def pick():
        trigger.click()
        with page.expect_response(lambda r: r.url.endswith('/pick-local-folder')) as result:
            page.get_by_role('button', name='打开本地文件夹', exact=True).click()
        assert result.value.ok
        return result.value.json()

    assert pick()['status'] == 'cancelled'
    assert client.get(API).json()['total'] == 0
    created = pick()['space']
    expect(trigger).to_contain_text('RAG')
    assert page.evaluate('window.browserPickerCalls') == 0
    assert not desktop.opened
    space_menu(page, 'RAG', right_click=True).get_by_role('menuitem', name='重命名').click()
    dialog = page.get_by_role('dialog', name='重命名空间')
    dialog.get_by_role('textbox', name='空间名称').fill('季度论文')
    dialog.get_by_role('button', name='保存').click()
    expect(trigger).to_contain_text('季度论文')
    assert pick()['space']['id'] == created['id']
    assert client.get(API).json()['total'] == 1
    assert not desktop.choices
    page.reload()
    with page.expect_response(lambda r: r.url.endswith('/open-local-folder')) as opened:
        space_menu(page, '季度论文').get_by_role('menuitem', name='打开文件夹').click()
    assert opened.value.json()['status'] == 'opened'
    assert desktop.opened == [original]
    space_menu(page, '季度论文').get_by_role('menuitem', name='从列表中移除').click()
    dialog = page.get_by_role('dialog', name='从列表中移除')
    dialog.get_by_role('button', name='取消').click()
    assert not client.get(f"{API}/{created['id']}").json()['archived_at']
    space_menu(page, '季度论文').get_by_role('menuitem', name='从列表中移除').click()
    dialog.get_by_role('button', name='移除', exact=True).click()
    expect(page.get_by_role('button', name='季度论文', exact=True)).to_have_count(0)
    assert client.get(f"{API}/{created['id']}").json()['archived_at']
    assert file.read_bytes() == b'notes'


def test_browser_legacy_open_does_not_implicitly_choose(desktop, workbench, tmp_path):
    page, client = workbench
    row = client.post(API, json={'name': 'RAG · bfab3f15', 'client_request_id': str(uuid4())}).json()
    me = client.get('/api/v1/auth/me').json()
    page.evaluate("""async ({owner, spaceId}) => {
      const handle = await (await navigator.storage.getDirectory()).getDirectoryHandle('RAG', {create: true})
      await new Promise((resolve, reject) => {
        const req = indexedDB.open('haigong-workspace-directories', 1)
        req.onupgradeneeded = () => {
          const data = req.result.createObjectStore('bindings', {keyPath:'requestId'})
          data.createIndex('owner','owner')
          data.createIndex('workspace',['owner','spaceId'],{unique:true})
        }
        req.onerror = () => reject(req.error)
        req.onsuccess = () => {
          const tx = req.result.transaction('bindings','readwrite')
          tx.oncomplete = () => { req.result.close(); resolve() }
          tx.onerror = () => reject(tx.error)
          tx.objectStore('bindings').put({owner:JSON.stringify(owner), spaceId, requestId:crypto.randomUUID(), handle})
        }
      })
    }""", {'owner': [me['org']['id'], me['membership_id']], 'spaceId': row['id']})
    page.reload()
    directory = tmp_path / 'RAG'
    directory.mkdir()
    (directory / '本机资料.txt').write_bytes(b'notes')
    desktop.choices.append(directory)
    space_menu(page, row['name']).get_by_role('menuitem', name='打开文件夹').click()
    dialog = page.get_by_role('dialog', name='关联空间文件夹')
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role('button', name='创建本地文件夹')).to_have_count(0)
    assert desktop.choices == [directory] and not desktop.opened
    dialog.get_by_role('button', name='关联原文件夹').click()
    expect(dialog).to_be_hidden()
    assert desktop.opened == [directory]
    page.reload()
    with page.expect_response(lambda r: r.url.endswith('/open-local-folder')) as reopened:
        space_menu(page, row['name']).get_by_role('menuitem', name='打开文件夹').click()
    assert reopened.value.json()['status'] == 'opened'
    assert reopened.value.request.post_data_json == {}
    assert desktop.opened == [directory, directory]
    page.locator('.ws-trigger').click()
    page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name=row['name'], exact=True).click()
    expect(page.locator('.ws-trigger')).to_contain_text(row['name'])
    page.get_by_role('textbox', name='输入内容', exact=True).fill('@')
    expect(page.get_by_role('option', name=re.compile('本机资料.txt'))).to_be_visible()
