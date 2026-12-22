"""真实 Vue 页面、受控 API 验证批量选择/部分失败/停止/手机布局；不访问业务数据。"""
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'knowledge-batch'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'mode': 'real_vue_controlled_api_no_database', 'result': 'running', 'checks': []}
now = '2026-10-25T04:00:00Z'
documents = [{
    'id': f'doc-{index}', 'knowledge_base_id': 'owned', 'file_id': f'file-{index}', 'name': f'规范{index + 1:02}.pdf',
    'status': 'failed' if index in (1, 3) else 'running' if index == 2 else 'ready',
    'file_status': 'deleted' if index == 3 else 'ready', 'stage': 'failed' if index in (1, 3) else 'embedding' if index == 2 else 'ready',
    'size_bytes': 103024, 'version': 1, 'active_version': 0 if index in (1, 2, 3) else 1,
    'chunk_count': 24, 'page_count': 5, 'error_code': None, 'error_message': None, 'updated_at': now, 'progress': None,
} for index in range(25)]
mutations, errors, unexpected, pending = [], [], [], []
fail_once = {'doc-1'}
delay_next = False


# 从未删除的模拟文档构造指定知识库及其统计。
def base(identifier):
    rows = [row for row in documents if row['status'] != 'deleted'] if identifier == 'owned' else documents[:2]
    return {'id': identifier, 'name': '海工资料库' if identifier == 'owned' else '共享只读库', 'description': '批量管理规范与项目资料。',
            'visibility': 'private' if identifier == 'owned' else 'organization', 'owner_id': 'member', 'can_manage': identifier == 'owned',
            'embedding_model_id': 'embedding', 'rerank_model_id': None, 'chunk_size': 900, 'chunk_overlap': 120, 'revision': 1,
            'document_count': len(rows), 'ready_count': sum(row['active_version'] > 0 for row in rows),
            'processing_count': sum(row['status'] in ('queued', 'running') for row in rows), 'created_at': now}


# 拦截批量入库相关接口，并在指定时机暂缓响应以验证页面状态。
def handle(route):
    global delay_next
    url = urlsplit(route.request.url)
    path, method = url.path.removeprefix('/api/v1'), route.request.method
    query = parse_qs(url.query)
    if path in ('/auth/refresh', '/auth/login'):
        result = {'access_token': 'batch-fixture-token'}
    elif path == '/auth/me':
        result = {'id': 'user', 'membership_id': 'member', 'username': 'batch-preview', 'display_name': '工作台管理员',
                  'org': {'id': 'org', 'name': '海工项目组'}, 'is_system_admin': False, 'authz_version': 1,
                  'permissions': ['chat:use', 'rag:read', 'rag:write', 'files:read', 'files:write']}
    elif path == '/conversations':
        result = {'items': [], 'total': 0, 'page': 1, 'page_size': 30}
    elif path == '/rag/options':
        result = {'embedding_models': [], 'rerank_models': [], 'worker_online': True, 'ocr_available': True, 'formats': ['.pdf'], 'max_upload_bytes': 20971520}
    elif path == '/rag/knowledge-bases':
        result = {'items': [base('owned'), base('shared')], 'total': 2, 'page': 1, 'page_size': 12}
    elif path.startswith('/rag/knowledge-bases/') and path.endswith('/documents'):
        identifier = path.split('/')[3]
        rows = [row for row in documents if row['status'] != 'deleted'] if identifier == 'owned' else documents[:2]
        page = int(query.get('page', ['1'])[0])
        result = {'items': rows[(page - 1) * 20:page * 20], 'total': len(rows), 'page': page, 'page_size': 20}
    elif path.startswith('/rag/documents/') and (method == 'DELETE' or path.endswith('/retry')):
        identifier = path.split('/')[3]
        mutations.append((method, identifier))
        if delay_next:
            delay_next = False
            pending.append((route, identifier))
            return
        if identifier in fail_once:
            fail_once.remove(identifier)
            route.fulfill(status=503, json={'error': {'code': 'STORAGE_UNAVAILABLE', 'message': '模拟存储暂时不可用'}})
            return
        row = next(row for row in documents if row['id'] == identifier)
        if method == 'DELETE':
            row['status'] = 'deleted'
        else:
            row.update(status='ready', stage='ready', version=row['version'] + 1, active_version=row['version'] + 1)
        result = {'ok': True}
    else:
        unexpected.append(path)
        route.fulfill(status=500, json={'error': {'code': 'UNEXPECTED', 'message': path}})
        return
    route.fulfill(json=result)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    page.route('**/api/v1/**', handle)
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto('http://127.0.0.1:15173/knowledge')
        expect(page.get_by_role('heading', name='海工资料库', exact=True)).to_be_visible()
        page.wait_for_load_state('networkidle')
        toolbar = page.locator('.knowledge-batch')
        expect(toolbar).not_to_be_visible()
        page.get_by_role('checkbox', name='选择文档 规范01.pdf', exact=True).check()
        page.get_by_role('checkbox', name='选择文档 规范02.pdf', exact=True).check()
        expect(page.get_by_role('checkbox', name='全选当前页文档', exact=True)).to_have_attribute('aria-checked', 'mixed')
        pagination = page.locator('.knowledge-documents .n-pagination')
        pagination.locator('.n-pagination-item--button').last.click()
        expect(page.locator('tbody tr')).to_have_count(5)
        page.get_by_role('checkbox', name='选择文档 规范21.pdf', exact=True).check()
        expect(toolbar).to_contain_text('已选 3 份')
        pagination.locator('.n-pagination-item--button').first.click()
        expect(page.get_by_role('checkbox', name='选择文档 规范01.pdf', exact=True)).to_be_checked()
        report['checks'].append('cross_page_selection_preserved_and_header_indeterminate')

        toolbar.get_by_role('button', name='批量重新索引', exact=True).click()
        page.get_by_role('dialog').get_by_role('button', name='确认重新索引', exact=True).click()
        expect(page.locator('.knowledge-batch-result')).to_contain_text('1 份失败')
        expect(page.locator('.knowledge-batch-result')).to_contain_text('模拟存储暂时不可用')
        expect(toolbar).to_contain_text('已选 1 份')
        expect(page.get_by_role('checkbox', name='选择文档 规范02.pdf', exact=True)).to_be_checked()
        assert mutations == [('POST', 'doc-0'), ('POST', 'doc-1'), ('POST', 'doc-20')]
        toolbar.get_by_role('button', name='重试失败项（1）', exact=True).click()
        expect(toolbar).to_contain_text('已选 0 份')
        assert mutations[-1] == ('POST', 'doc-1')
        report['checks'].append('partial_failure_retains_only_failed_selection_and_failed_retry_uses_real_page_action')

        for index in (3, 4, 5):
            page.get_by_role('checkbox', name=f'选择文档 规范{index:02}.pdf', exact=True).check()
        before = len(mutations)
        toolbar.get_by_role('button', name='批量重新索引', exact=True).click()
        expect(page.get_by_role('dialog')).to_contain_text('重新索引 1 份文档')
        page.get_by_role('dialog').get_by_role('button', name='确认重新索引', exact=True).click()
        expect(page.locator('.knowledge-batch-result')).to_contain_text('2 份已跳过')
        assert mutations[before:] == [('POST', 'doc-4')]
        toolbar.get_by_role('button', name='清空选择', exact=True).click()
        report['checks'].append('active_jobs_and_unavailable_originals_skipped_without_mutation_requests')

        for index in (6, 7):
            page.get_by_role('checkbox', name=f'选择文档 规范{index:02}.pdf', exact=True).check()
        toolbar.get_by_role('button', name='批量移出', exact=True).click()
        expect(page.get_by_role('dialog')).to_contain_text('文件空间中的原件保留')
        before = len(mutations)
        page.get_by_role('dialog').get_by_role('button', name='取消', exact=True).click()
        assert len(mutations) == before
        toolbar.get_by_role('button', name='批量移出', exact=True).click()
        page.get_by_role('dialog').get_by_role('button', name='确认移出', exact=True).click()
        expect(page.locator('.knowledge-batch-result')).to_contain_text('已移出 2 份')
        assert mutations[before:] == [('DELETE', 'doc-5'), ('DELETE', 'doc-6')]
        report['checks'].append('bulk_remove_requires_confirmation_and_cancel_sends_no_requests')

        pagination.locator('.n-pagination-item--button').last.click()
        expect(page.locator('tbody tr')).to_have_count(3)
        page.get_by_role('checkbox', name='全选当前页文档', exact=True).check()
        expect(toolbar).to_contain_text('已选 3 份')
        toolbar.get_by_role('button', name='批量移出', exact=True).click()
        page.get_by_role('dialog').get_by_role('button', name='确认移出', exact=True).click()
        expect(page.locator('tbody tr')).to_have_count(20)
        expect(page.get_by_role('checkbox', name='选择文档 规范01.pdf', exact=True)).to_be_visible()
        report['checks'].append('removing_last_page_returns_to_valid_previous_page')

        for index in (1, 5):
            page.get_by_role('checkbox', name=f'选择文档 规范{index:02}.pdf', exact=True).check()
        page.set_viewport_size({'width': 390, 'height': 844})
        page.wait_for_load_state('networkidle')
        toolbar.scroll_into_view_if_needed()
        expect(page.locator('.n-message')).to_have_count(0, timeout=10000)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(artifacts / 'mobile.png'), full_page=True)
        page.set_viewport_size({'width': 320, 'height': 700})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        expect(toolbar.get_by_role('button', name='批量移出', exact=True)).to_be_visible()
        page.set_viewport_size({'width': 1440, 'height': 1000})
        toolbar.scroll_into_view_if_needed()
        page.screenshot(path=str(artifacts / 'desktop.png'), full_page=True)
        report['checks'].append('batch_toolbar_fits_desktop_390_and_320_pixels')

        before = len(mutations)
        delay_next = True
        toolbar.get_by_role('button', name='批量移出', exact=True).click()
        with page.expect_request(lambda request: request.method == 'DELETE' and '/rag/documents/' in request.url):
            page.get_by_role('dialog').get_by_role('button', name='确认移出', exact=True).click()
        expect(toolbar.get_by_role('button', name='停止提交', exact=True)).to_be_enabled()
        toolbar.get_by_role('button', name='停止提交', exact=True).click()
        assert len(pending) == 1
        route, identifier = pending.pop()
        next(row for row in documents if row['id'] == identifier)['status'] = 'deleted'
        route.fulfill(json={'ok': True})
        expect(page.locator('.knowledge-batch-result')).to_contain_text('1 份未提交')
        assert len(mutations) == before + 1
        report['checks'].append('stop_during_pending_request_prevents_remaining_submissions')

        page.locator('.knowledge-choice').filter(has_text='共享只读库').click()
        expect(page.get_by_role('heading', name='共享只读库', exact=True)).to_be_visible()
        expect(page.get_by_role('region', name='文档批量操作')).to_have_count(0)
        expect(page.get_by_role('checkbox', name='全选当前页文档', exact=True)).to_have_count(0)
        page.locator('.knowledge-choice').filter(has_text='海工资料库').click()
        expect(toolbar).to_contain_text('已选 0 份')
        report['checks'].append('read_only_library_has_no_mutation_controls_and_switch_clears_selection')
        assert not errors, errors
        assert not unexpected, unexpected
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        page.screenshot(path=str(artifacts / 'failure.png'), full_page=True)
        raise
    finally:
        report.update(page_errors=errors, unexpected_requests=unexpected)
        (artifacts / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
        print(json.dumps(report, ensure_ascii=True))
