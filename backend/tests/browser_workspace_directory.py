"""从网页选择本机目录文件，经过实际连接器上传，再在 Ask 中定位到磁盘原件。"""
from hashlib import sha256
from uuid import UUID

from playwright.sync_api import expect
from sqlalchemy.orm import Session

from app.models.entities import Message
from tests.browser_project_workspaces import isolated_http, workbench, workspace
from tests.test_ask_files import excerpts, record
from tests.test_autonomous_tasks import reply
from tests.test_chat_runs import configured, mocked
from tests.test_local_directory_flow import invoke
from tests.test_project_workspace_conversations import data, move


def test_open_folder_without_picker_from_empty_draft(workbench):
    page, member = workbench
    page.evaluate("Object.defineProperty(window, 'showDirectoryPicker', {value: undefined}); true")
    trigger = page.locator('.ws-trigger')
    open_folder = page.get_by_role('button', name='打开本地文件夹', exact=True)
    trigger.click()
    open_folder.click()
    page.get_by_role('button', name='取消', exact=True).click()
    assert member.get('/api/v1/workspaces').json()['total'] == 0
    trigger.click()
    open_folder.click()
    page.get_by_placeholder('例如：海上风机基础复核').fill('设备项目')
    page.get_by_role('button', name='继续连接', exact=True).click()
    expect(page.get_by_role('button', name='生成配对码', exact=True)).to_be_visible()
    expect(trigger).to_contain_text('设备项目')
    assert member.get('/api/v1/workspaces').json()['total'] == 1


def test_click_local_file_wait_for_device_then_ask(workbench, isolated_http, environment, owner_engine, tmp_path, monkeypatch):
    page, member = workbench
    _, _, _, conversation = configured(environment, 'api')
    project = workspace(member, '本机测量资料')
    data(move(member, conversation, project, 0))
    base = f'/api/v1/workspaces/{project}/connector'
    conversation_url = '/api/v1/conversations/' + conversation
    code = data(member.post(base + '/pairing'))['pairing_code']
    root, state = tmp_path / '试验记录', tmp_path / '设备状态'
    (root / '实测').mkdir(parents=True)
    content = record('Foundation displacement result is 29 mm.')
    (root / '实测' / '读数.pdf').write_bytes(content)
    (root / '封存.txt').write_text('本轮未选择的材料', encoding='utf-8')
    invoke(state, 'pair', '--server', isolated_http, '--code', code, '--folder', root)
    invoke(state, 'run', '--once')

    # 浏览器缺少原生目录选择器时，从同一入口连接已配对的设备目录。
    page.add_init_script("Object.defineProperty(window, 'showDirectoryPicker', {value: undefined})")
    page.goto(isolated_http + '/chat/' + conversation)
    page.locator('.ws-trigger').click()
    page.get_by_role('button', name='打开本地文件夹', exact=True).click()
    file_button = page.get_by_role('button', name='引用本机文件 实测/读数.pdf', exact=True)
    expect(file_button).to_be_visible()
    assert all(not f['file_id'] for f in data(member.get(base + '/files'))['items'])
    file_button.click()
    expect(page.get_by_role('button', name='取消自动引用')).to_be_visible()
    invoke(state, 'run', '--once')
    expect(page.locator('.draft-attachment')).to_contain_text('读数.pdf', timeout=15000)
    catalog = data(member.get(base + '/files'))['items']
    chosen = next(f for f in catalog if f['relative_path'] == '实测/读数.pdf')
    assert chosen['sha256'] == sha256(content).hexdigest()
    assert not next(f for f in catalog if f['relative_path'] == '封存.txt')['file_id']

    def cite(request):
        part = next(p for p in excerpts(request) if '29 mm' in p['text'])
        return reply('实测位移为 29 mm。' + part['ref'])
    mocked(monkeypatch, cite)
    page.get_by_role('textbox', name='输入内容', exact=True).fill('这份本机原件的位移测量值是多少？')
    page.get_by_role('checkbox', name='本次读取附件').check()
    with page.expect_request(lambda req: req.url.endswith(conversation_url + '/runs') and req.method == 'POST') as sent:
        page.get_by_role('button', name='基于文件提问', exact=True).click()
    assert sent.value.post_data_json['attachment_entry_ids'] == {chosen['file_id']: chosen['entry_id']}
    sources = page.get_by_role('region', name='附件依据')
    expect(sources).to_be_visible(timeout=20000)
    sources.get_by_role('button').first.click()
    expect(sources).to_contain_text('29 mm')
    messages = data(member.get(conversation_url + '/messages'))['items']
    answer = next(m for m in messages if m['role'] == 'assistant' and m['status'] == 'complete')
    citation = answer['run']['file_sources']['citations'][0]
    assert citation['file_id'] == chosen['file_id'] and citation['sha256'] == sha256(content).hexdigest()
    url = f'{conversation_url}/messages/{answer["id"]}/file-citations/{citation["n"]}/download'
    assert member.get(url).content == content
    with Session(owner_engine) as db:
        material = db.get(Message, UUID(answer['id'])).run_details['_workspace_snapshot']['materials'][0]
        assert (material['entry_id'], material['file_id'], material['sha256']) == (
            chosen['entry_id'], chosen['file_id'], chosen['sha256'])
