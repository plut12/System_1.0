"""用浏览器验证会话搜索与恢复、文件筛选、知识库提问入口及移动端布局。"""
import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'artifacts/ui-interaction-improvements'
OUT.mkdir(parents=True, exist_ok=True)
fixture = ROOT / 'frontend/tests/browser_workbuddy_integration.py'
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
fixture = ROOT / 'backend/tests/browser_knowledge_batch.py'
ks = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ks)
ns['CHATS']['archived'] = {**copy.deepcopy(ns['CHATS']['plain']), 'id': 'archived', 'title': '已归档的疲劳分析'}
ns['MESSAGES']['archived'] = []
archived = {'archived'}
FILES = [{'id': f'file-{i}', 'name': '指定疲劳报告.pdf' if i == 25 else f'海工规范{i:02}.pdf',
          'owner_id': 'member', 'size_bytes': 1048576, 'status': 'ready', 'created_at': ns['NOW'],
          'knowledge_bases': [{'id': 'shared', 'name': '共享只读库', 'status': 'ready', 'stage': 'ready', 'active_version': 1}]} for i in range(26)]
errors, unexpected, checks = [], [], []
requests = []


# 按是否所有者设置知识库的权限和统计数据。
def base(identifier):
    row = ks['base'](identifier)
    row.update(chunk_count=528, failed_count=2, total_size_bytes=2575600,
               is_owner=identifier == 'owned', effective_actions=['kb.update', 'acl.manage'] if identifier == 'owned' else [])
    return row


# 根据路径和方法模拟知识库资源操作的响应。
def handle(route):
    parts = urlsplit(route.request.url)
    path, method = parts.path.removeprefix('/api/v1'), route.request.method
    query = parse_qs(parts.query)
    requests.append((method, path, query))
    if path == '/auth/me':
        result = {'id': 'user', 'membership_id': 'member', 'username': 'preview', 'display_name': '界面验收',
                  'org': {'id': 'org', 'name': '海工项目组'}, 'is_system_admin': True, 'authz_version': 1,
                  'permissions': ['chat:use', 'agents:use', 'skills:use', 'files:read', 'files:write', 'rag:read', 'rag:write',
                                  'agents:manage', 'skills:manage', 'models:manage', 'memory:manage_self', 'users:manage', 'roles:manage']}
    elif path == '/conversations' and method == 'GET':
        only_archived = query.get('archived', ['false'])[0] == 'true'
        needle = query.get('q', [''])[0]
        rows = [v for k, v in ns['CHATS'].items() if (k in archived) == only_archived and needle in v['title']]
        result = {'items': rows, 'total': len(rows), 'page': 1, 'page_size': 15}
    elif path.endswith('/restore'):
        ident = path.split('/')[2]
        archived.discard(ident)
        result = ns['CHATS'][ident]
    elif path == '/files' and method == 'GET':
        needle = query.get('q', [''])[0]
        rows = [r for r in FILES if needle in r['name']]
        page = int(query.get('page', ['1'])[0]); size = int(query.get('page_size', ['20'])[0])
        result = {'items': rows[(page-1)*size:page*size], 'total': len(rows), 'page': page, 'page_size': size}
    elif path == '/rag/options':
        result = {'embedding_models': [{'id': 'embedding', 'name': '默认嵌入模型', 'is_default': True, 'provider': 'api', 'model_name': 'fixture'}],
                  'rerank_models': [], 'worker_online': True, 'ocr_available': True, 'formats': ['.pdf', '.txt'], 'max_upload_bytes': 20971520}
    elif path == '/rag/knowledge-bases':
        needle = query.get('q', [''])[0]
        rows = [base(k) for k in ('owned', 'shared') if needle in base(k)['name']]
        result = {'items': rows, 'total': len(rows), 'page': 1, 'page_size': 12}
    elif path.startswith('/rag/knowledge-bases/') and path.endswith('/documents'):
        needle = query.get('q', [''])[0]; state = query.get('status', [''])[0]
        rows = [dict(r, effective_actions=['doc.preview', 'doc.download', 'doc.update', 'doc.remove']) for r in ks['documents'] if needle in r['name']]
        if state: rows = [r for r in rows if r['status'] in (['queued', 'running'] if state == 'processing' else [state])]
        if query.get('document_id'): rows = [r for r in rows if r['id'] == query['document_id'][0]]
        page = int(query.get('page', ['1'])[0]); size = 20
        result = {'items': rows[(page-1)*size:page*size], 'total': len(rows), 'page': page, 'page_size': size}
    elif path.startswith('/rag/knowledge-bases/'):
        result = base(path.split('/')[3])
    elif path in ('/skills/catalog', '/tools/catalog'):
        result = {'items': []}
    else:
        return ns['handle'](route)
    route.fulfill(json=result)


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1366, 'height': 768}, reduced_motion='reduce')
    page.set_default_timeout(15000)
    page.route('**/api/v1/**', handle)
    page.on('pageerror', lambda e: errors.append(str(e)))
    try:
        page.goto(ns['BASE'] + '/chat/plain')
        field = page.get_by_role('textbox', name='输入内容', exact=True)
        draft = '分析导管架疲劳寿命，保留这份尚未发送的需求。'
        field.fill(draft)
        page.locator('.desktop-sidebar a[href="/chat/expert"]').click()
        page.locator('.desktop-sidebar a[href="/chat/plain"]').click()
        expect(field).to_have_value(draft)
        page.reload()
        expect(field).to_have_value(draft)
        checks.append('draft_survives_history_navigation_and_reload')

        page.get_by_label('上传会话附件', exact=True).set_input_files({'name': '材料.txt', 'mimeType': 'text/plain', 'buffer': b'review'})
        save = page.get_by_role('button', name='仅保存到会话', exact=True)
        expect(save).to_contain_text('保存')
        page.screenshot(path=str(OUT / 'chat-attachment-desktop.png'))
        checks.append('attachment_save_is_visible_button_text')

        page.locator('.desktop-sidebar .history-search-trigger').click()
        modal = page.get_by_role('dialog')
        modal.get_by_role('textbox', name='搜索会话标题', exact=True).fill('普通')
        expect(modal.locator('.history-search-row')).to_have_count(1)
        modal.get_by_role('textbox', name='搜索会话标题', exact=True).fill('')
        modal.get_by_role('button', name='已归档', exact=True).click()
        expect(modal).to_contain_text('已归档的疲劳分析')
        modal.get_by_role('button', name='恢复会话 已归档的疲劳分析', exact=True).click()
        page.wait_for_url('**/chat/archived')
        expect(modal).not_to_be_visible()
        checks.append('server_title_search_and_archive_restore_navigation')

        page.goto(ns['BASE'] + '/files')
        page.get_by_role('textbox', name='搜索文件名称', exact=True).fill('指定疲劳')
        page.locator('.file-filters').get_by_role('button', name='搜索', exact=True).click()
        expect(page.locator('.files-page')).to_contain_text('指定疲劳报告.pdf')
        expect(page.locator('.table-scroll tbody tr')).to_have_count(1)
        page.locator('.table-scroll a').filter(has_text='共享只读库').click()
        page.wait_for_url('**/knowledge?kb=shared')
        expect(page.locator('.knowledge-title')).to_contain_text('共享只读库')
        page.reload()
        expect(page.locator('.knowledge-title')).to_contain_text('共享只读库')
        checks.append('file_search_across_pages_and_exact_library_navigation_reload')

        page.goto(ns['BASE'] + '/knowledge?kb=owned')
        expect(page.locator('.knowledge-title')).to_contain_text('海工资料库')
        page.screenshot(path=str(OUT / 'knowledge-desktop.png'))
        first = page.locator('.knowledge-documents tbody tr').first
        expect(first).to_be_visible()
        box = first.bounding_box()
        assert box['y'] + box['height'] <= 768, box
        ask = page.get_by_role('button', name='基于此库提问', exact=True)
        ask.click()
        page.wait_for_url('**/chat/created-*')
        assert ns['CREATES'][-1]['knowledge_base_ids'] == ['owned']
        checks.append('knowledge_first_row_above_fold_and_chat_carries_selected_library')

        for path, name in [('/', 'home'), ('/files', 'files'), ('/knowledge?kb=owned', 'knowledge')]:
            page.set_viewport_size({'width': 375, 'height': 812})
            page.goto(ns['BASE'] + path)
            page.wait_for_timeout(700)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), name
            page.screenshot(path=str(OUT / f'{name}-mobile.png'))
            if name == 'home':
                assert page.locator('.composer-submit').bounding_box()['height'] >= 44
            if name == 'files':
                expect(page.get_by_role('button', name='下载 海工规范00.pdf', exact=True)).to_be_visible()
        checks.append('375px_layouts_and_accessible_touch_actions')
        assert not errors, errors
        assert not ns['UNEXPECTED'], ns['UNEXPECTED']
    except Exception:
        page.screenshot(path=str(OUT / 'failure.png'))
        raise
    finally:
        (OUT / 'browser-report.json').write_text(json.dumps({'checks': checks, 'page_errors': errors, 'unexpected': ns['UNEXPECTED']}, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
        print(json.dumps({'checks': checks, 'page_errors': errors}, ensure_ascii=True))
