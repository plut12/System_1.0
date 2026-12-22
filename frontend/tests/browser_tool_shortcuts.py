"""使用隔离接口检查快捷操作和导出草稿隔离。启动本地前端后运行。"""
from pathlib import Path
from urllib.parse import urlsplit
from datetime import datetime, UTC, timedelta

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
assert urlsplit(ns['BASE']).hostname in ('127.0.0.1', 'localhost')

tools = [
    {'key': key, 'name': name, 'available': True, 'direct_available': True, 'direct_supported': True, 'sandbox_allow_projects': True,
     'description': name, 'output_formats': ['MD'], 'category': '规划执行', 'version': '1'}
    for key, name in [('export-docx', 'Word 文档导出'), ('export-pdf', 'PDF 文档导出'),
                      ('csv_statistics', 'CSV 统计'), ('read_file', '资料文件读取'), ('list_files', '文件空间目录'),
                      ('web_search', '公开资料检索'), ('save_markdown', 'Markdown 交付')]
]
tools.append({**tools[0], 'key': 'load_skill', 'name': '加载技能规程', 'direct_supported': False})
reply = {'id': 'a-1', 'role': 'assistant', 'status': 'complete', 'content': '核查测点的记录。',
         'created_at': ns['NOW'], 'attachments': []}
ns['MESSAGES']['plain'] = [reply]
ns['MESSAGES']['expert'] = [{**reply, 'id': 'expert-reply', 'run': {'agent_key': ns['AGENT']['key']}}]
ns['CHATS']['expert'].update(expert_release_id='release-1',
                             expert={'release_id': 'release-1', 'release_no': 1, 'display_name': ns['AGENT']['name']})
ns['CHATS']['plain'].update(project_workspace_id='demo', project_workspace_name='测点核查')
ns['STATE']['start_status'] = 'completed'
source = {'id': 'ref-1', 'title': '测点清单', 'source': '单据甲', 'text': '用于核查的样本，不应保存到草稿。',
          'expires_at': (datetime.now(UTC) + timedelta(minutes=45)).isoformat(), 'truncated': False}
reads = []


def handle(route):
    parts = urlsplit(route.request.url)
    if parts.hostname not in ('127.0.0.1', 'localhost'):
        return route.abort()
    path = parts.path
    if not path.startswith('/api/v1/'):
        return route.continue_()
    if path == '/api/v1/tools':
        route.fulfill(json=tools)
    elif path in ('/api/v1/integrations', '/api/v1/integrations/catalog'):
        route.fulfill(json={'items': [{'id': 'board', 'name': '项目台账', 'kind': 'openapi',
                                       'actions': [{'key': 'list', 'name': '查看清单', 'effect': 'read'}],
                                       'connection': {'id': 'binding', 'status': 'connected', 'account_label': '测试账号'}}],
                            'devices': [], 'templates': []})
    elif path == '/api/v1/integrations/board/read':
        reads.append(route.request.post_data_json)
        route.fulfill(json=source)
    elif path == '/api/v1/workspaces/demo/connector':
        route.fulfill(json={'binding': {'status': 'connected', 'online': False, 'device_name': '测点电脑'}, 'writable': True})
    elif path == '/api/v1/files/chat-attachments':
        route.fulfill(json={'id': 'file1', 'name': '样本.csv', 'status': 'ready', 'size_bytes': 32})
    elif path == '/api/v1/skills':
        route.fulfill(json=[])
    else:
        ns['handle'](route)


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1340, 'height': 860}, reduced_motion='reduce')
    page.set_default_timeout(12000)
    page.set_default_navigation_timeout(45000)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.route('**/*', handle)
    page.goto(ns['BASE'] + '/agents?tab=tools')
    expect(page.locator('.shortcut-grid button')).to_have_count(4)
    expect(page.get_by_text('加载技能规程')).to_have_count(0)
    page.get_by_role('button', name='查看Word 文档导出工具').click()
    dialog = page.get_by_role('dialog')
    run = dialog.get_by_role('button', name='在对话中使用')
    expect(run).to_be_disabled()
    dialog.get_by_label('选择原会话').select_option('plain')
    expect(dialog.get_by_label('导出来源')).to_have_value('a-1')
    run.click()
    expect(page.locator('.turn-selection')).to_contain_text('Word 文档导出')
    expect(page.locator('.turn-selection select')).to_have_value('reply/a-1')
    page.locator('.turn-selection').get_by_role('button', name='移除').click()
    assert not ns['STARTS'] and not ns['CREATES']
    draft = page.get_by_role('textbox', name='输入内容', exact=True)
    draft.fill('点击导出时保留这份草稿')
    page.locator('input[type=file]').first.set_input_files(
        {'name': '样本.csv', 'mimeType': 'text/csv', 'buffer': b'a,b\n1,2\n'})
    page.get_by_role('button', name='统计 CSV', exact=True).click()
    expect(page.locator('.turn-selection')).to_contain_text('CSV 统计')
    assert not ns['STARTS']
    page.set_viewport_size({'width': 375, 'height': 812})
    page.get_by_role('button', name='导出', exact=True).first.click()
    expect(dialog).to_contain_text(reply['content'])
    expect(dialog).to_contain_text('测点电脑')
    expect(dialog).to_contain_text('当前离线')
    with page.expect_download() as download:
        dialog.get_by_role('button', name='下载 Markdown').click()
    assert Path(download.value.path()).read_text(encoding='utf-8') == reply['content']
    page.get_by_role('button', name='导出', exact=True).first.click()
    dialog.get_by_role('button', name='生成 PDF').click()
    expect(dialog).to_have_count(0)
    page.wait_for_load_state('networkidle')
    assert len(ns['STARTS']) == 1
    request = ns['STARTS'][0]
    assert request['selection'] == {'key': 'export-pdf', 'kind': 'tool', 'source_message_id': 'a-1'}
    assert not request.get('attachment_ids') and not request.get('integration_source_id')
    assert request['content'] == 'PDF 文档导出'
    expect(draft).to_have_value('点击导出时保留这份草稿')
    expect(page.locator('.turn-selection')).to_contain_text('CSV 统计')
    expect(page.locator('.draft-attachment')).to_contain_text('样本.csv')

    page.set_viewport_size({'width': 1340, 'height': 860})
    page.goto(ns['BASE'] + '/chat/expert')
    page.get_by_role('button', name='导出', exact=True).first.click()
    expect(dialog).to_contain_text('下载 Markdown')
    expect(dialog.get_by_role('button', name='生成 PDF')).to_have_count(0)
    expect(dialog.get_by_role('button', name='生成 Word')).to_have_count(0)
    with page.expect_download() as download:
        dialog.get_by_role('button', name='下载 Markdown').click()
    assert Path(download.value.path()).read_text(encoding='utf-8') == reply['content']
    draft.fill('核对测点清单')
    page.get_by_role('button', name='添加资料', exact=True).click()
    page.get_by_role('menuitem', name='使用连接器', exact=True).click()
    dialog.get_by_label('指定资料编号').fill('record-1')
    dialog.get_by_role('button', name='仅读取此资料').click()
    expect(dialog).to_contain_text(source['text'])
    dialog.get_by_role('button', name='用于本次任务').click()
    pill = page.get_by_role('button', name='移除本次外部来源')
    expect(pill).to_be_visible()
    page.get_by_role('button', name='查看对话记录').click()
    expect(pill).to_be_visible()
    page.get_by_role('button', name='返回专家工作区').click()
    expect(pill).to_be_visible()
    page.reload()
    expect(draft).to_have_value('核对测点清单')
    expect(pill).to_be_visible()
    assert not page.evaluate('text => JSON.stringify(sessionStorage).includes(text)', source['text'])
    page.goto(ns['BASE'] + '/agents?tab=tools')
    page.get_by_role('button', name='查看公开资料检索工具').click()
    dialog.get_by_label('使用位置').select_option('expert')
    run.click()
    expect(page.get_by_text('草稿已有外部资料', exact=False).first).to_be_visible()
    expect(dialog).to_be_visible()
    page.goto(ns['BASE'] + '/chat/expert')
    expect(pill).to_be_visible()
    expect(draft).to_have_value('核对测点清单')
    expect(page.locator('.turn-selection')).to_have_count(0)
    assert len(ns['STARTS']) == 1 and len(reads) == 1
    draft.press('Enter')
    expect(pill).to_have_count(0)
    expect(draft).to_have_value('')
    assert len(ns['STARTS']) == 2
    assert ns['STARTS'][-1]['integration_source_id'] == source['id']
    assert ns['STARTS'][-1]['expected_expert_release_id'] == 'release-1'
    assert not errors, errors
    browser.close()
    print('PASS: grouped shortcuts, source conflict, CSV draft, export isolation, expert download and source recovery')
