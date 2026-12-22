"""真实Vue与受控API验证知识引用侧栏；不读取业务数据，不调用模型。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'rag-citation-sidebar'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'mode': 'real_vue_controlled_api_no_database', 'result': 'running', 'checks': []}
now = '2026-10-25T05:00:00Z'
model = {'id': 'citation-model', 'name': '知识问答模型', 'model_name': 'test-chat', 'provider': 'api', 'is_default': True, 'is_available': True}
chats = [{
    'id': ident, 'title': title, 'created_at': now, 'updated_at': now, 'model_config_id': model['id'],
    'selected_model': model, 'chat_mode': 'ask', 'agent_key': None, 'knowledge_base_ids': ['kb'],
} for ident, title in [('citations', '引用来源与检索片段'), ('streaming', '生成中的引用'), ('empty', '无证据问答')]]


# 构造带引用编号、分块标识和文档归属的检索来源。
def source(number, name='海工安全规范.pdf', page=None):
    return {'n': number, 'chunk_id': f'{name}-{number}', 'document_id': 'doc-a' if '安全' in name else 'doc-b',
            'document_version': 2, 'knowledge_base_id': 'kb', 'file_id': 'file', 'filename': name,
            'page': page or number, 'locator': f'第 {page or number} 页', 'chapter_path': f'第{number}章',
            'text': f'片段{number}的原文：' + ('救生设备检查须保留完整记录。' * 35) + '\n<script>window.sourceXss=true</script>',
            'score': .92 if number < 3 else .047, 'channels': ['bm25', 'vector', 'rerank'] if number < 3 else ['bm25', 'vector']}


a = [source(1), source(2, page=10), source(3)]
b = [source(1, '船舶维护规范.pdf', 18)]
revoked = False
streaming = True
errors, unexpected, downloads = [], [], []


# 将来源列表封装成一个可关联到回答的检索记录。
def rag(items, cited, ident='retrieval-a', state='ready'):
    return {'retrieval_id': ident, 'knowledge_base_ids': ['kb'], 'strategy': 'bm25_vector_rrf', 'chunk_count': 50,
            'candidate_count': len(items), 'hit_count': len(items), 'rerank': 'applied', 'degraded': False, 'warnings': [],
            'duration_ms': 350, 'evidence_count': len(items), 'state': state, 'candidates': items, 'citations': cited,
            'unresolved_citation_numbers': [99] if ident == 'retrieval-a' else []}


# 为引用展示场景组装用户提问与对应的回答消息。
def messages(identifier):
    user = {'id': 'question', 'role': 'user', 'content': '请说明检查要求并给出来源。', 'created_at': now, 'attachments': [], 'status': 'complete'}
    # 构造带正文和引用信息的助手消息。
    def answer(ident, content, context, status='complete'):
        return {'id': ident, 'role': 'assistant', 'content': content, 'created_at': now, 'attachments': [], 'status': status,
                'reply_to_id': user['id'], 'run': {'model_name': 'test-chat', 'rag': context}}
    if identifier == 'streaming':
        return [user, answer('live-answer', '生成中也可核对资料[1]。', rag(a, [] if streaming else [a[0]], 'retrieval-live'), 'streaming' if streaming else 'complete')]
    if identifier == 'empty':
        return [user, answer('empty-answer', '本轮资料不足，暂时不能确认。', rag([], [], 'retrieval-empty', 'no_evidence'))]
    return [user,
            answer('answer-a', '救生设备每月检查[1][2]。未匹配编号[99]。\n\n`示例[1]` 和 [普通链接](https://example.com)\n\n<script>window.answerXss=true</script>', rag([] if revoked else a, [] if revoked else a[:2], state='unavailable' if revoked else 'ready')),
            {**user, 'id': 'question-b', 'content': '另外一份文档的要求呢？'},
            answer('answer-b', '船舶维护按另一份资料处理[1]。', rag(b, b, 'retrieval-b'))]


# 按请求提供引用验收所需的身份、会话和回答数据。
def handle(route):
    path = urlsplit(route.request.url).path.removeprefix('/api/v1')
    if path in ('/auth/refresh', '/auth/login'): result = {'access_token': 'citations-fixture'}
    elif path == '/auth/me':
        result = {'id': 'user', 'membership_id': 'member', 'username': 'fixture', 'display_name': '项目成员',
                  'org': {'id': 'org', 'name': '海工项目组'}, 'is_system_admin': False, 'authz_version': 1,
                  'permissions': ['chat:use', 'rag:read', 'files:read']}
    elif path == '/conversations/options':
        result = {'models': [model], 'skills': [], 'knowledge': {'available': True, 'items': [{'id': 'kb', 'name': '项目知识库'}]},
                  'max_attachments': 10, 'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/conversations': result = {'items': chats, 'total': len(chats), 'page': 1, 'page_size': 30}
    elif path == '/capability-library': result = {'items': []}
    elif path.startswith('/conversations/'):
        identifier = path.split('/')[2]
        if path.endswith('/messages'):
            rows = messages(identifier)
            result = {'items': rows, 'total': len(rows), 'page': 1, 'page_size': 30}
        elif path.endswith('/memory'): result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        else: result = next(chat for chat in chats if chat['id'] == identifier)
    elif path.startswith('/rag/documents/') and path.endswith('/download'):
        downloads.append(path)
        route.fulfill(body=b'%PDF-1.4\nfixture', content_type='application/pdf', headers={'Content-Disposition': 'attachment; filename="source.pdf"'})
        return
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
        page.goto('http://127.0.0.1:15173/chat/citations')
        first = page.locator('.assistant-message').filter(has_text='救生设备每月检查')
        second = page.locator('.assistant-message').filter(has_text='船舶维护按另一份资料')
        expect(first.get_by_role('button', name='查看引用来源 2', exact=True)).to_be_visible()
        expect(page.locator('.rag-source')).to_have_count(0)
        expect(first.get_by_role('button', name='查看引用来源 99', exact=True)).to_have_count(0)
        expect(first.locator('code')).to_have_text('示例[1]')
        expect(first.locator('a')).to_have_attribute('rel', 'noopener noreferrer')
        report['checks'].append('inline_citations_distinct_and_unknown_code_and_external_links_not_hijacked')

        first.get_by_role('button', name='查看引用来源 2', exact=True).click()
        drawer = page.locator('.rag-evidence-drawer')
        active = drawer.locator('.rag-source.is-active')
        expect(active).to_have_attribute('data-source-number', '2')
        expect(active).to_contain_text('第 10 页')
        expect(active.locator('.rag-source-text')).to_have_class('rag-source-text is-expanded')
        expect(drawer.locator('.rag-source')).to_have_count(2)
        box = drawer.bounding_box()
        assert box and 550 <= box['width'] <= 570 and box['x'] >= 870
        page.screenshot(path=str(artifacts / 'citations-desktop.png'), full_page=True)
        report['checks'].append('citation_click_opens_right_drawer_locates_and_expands_exact_number')

        with page.expect_download() as event:
            active.get_by_role('button', name='下载来源原件', exact=True).click()
        assert event.value.suggested_filename == '海工安全规范.pdf'
        assert downloads == ['/rag/documents/doc-a/download']
        report['checks'].append('source_download_uses_authorized_document_endpoint')

        drawer.get_by_role('tab', name='检索片段 3', exact=True).click()
        expect(drawer.locator('.rag-candidate')).to_have_count(3)
        expect(drawer.locator('.rag-candidate.is-cited')).to_have_count(2)
        unused = drawer.locator('[data-source-number="3"]')
        expect(unused).to_contain_text('融合排序分 0.047')
        expect(drawer.locator('[data-source-number="2"]')).to_contain_text('重排分数 0.920')
        unused.get_by_role('button', name='展开片段 3 海工安全规范.pdf', exact=True).click()
        expect(unused.locator('.rag-source-text')).to_have_class('rag-source-text is-expanded')
        assert page.evaluate('!window.sourceXss && !window.answerXss')
        page.screenshot(path=str(artifacts / 'retrieved-desktop.png'), full_page=True)
        report['checks'].append('retrieved_tab_marks_cited_sources_expands_text_and_labels_actual_score_type')
        page.keyboard.press('Escape')
        expect(drawer).to_have_count(0)
        expect(first.get_by_role('button', name='查看引用来源 2', exact=True)).to_be_focused()
        report['checks'].append('escape_closes_drawer_and_returns_keyboard_focus')

        second.get_by_role('button', name='查看引用来源 1', exact=True).click()
        expect(drawer.locator('.rag-source.is-active')).to_contain_text('船舶维护规范.pdf')
        expect(drawer).not_to_contain_text('海工安全规范.pdf')
        page.keyboard.press('Escape')
        first.get_by_role('button', name='检索片段（3）', exact=True).click()
        expect(drawer.get_by_role('tab', name='检索片段 3', exact=True)).to_have_attribute('aria-selected', 'true')
        page.keyboard.press('Escape')
        report['checks'].append('same_numbers_in_different_answers_do_not_cross_link_and_shortcuts_choose_tab')

        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            first.get_by_role('button', name='查看引用来源 1', exact=True).click()
            expect(drawer.locator('.rag-source.is-active')).to_contain_text('海工安全规范.pdf')
            expect(drawer.get_by_role('tab', name='引用来源 2', exact=True)).to_be_in_viewport()
            expect(drawer.locator('.rag-source.is-active .rag-source-toggle')).to_be_in_viewport()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert drawer.bounding_box()['width'] <= width
            page.screenshot(path=str(artifacts / f'citations-mobile-{width}.png'), full_page=True)
            page.keyboard.press('Escape')
        report['checks'].append('390_and_320_pixel_drawer_and_source_content_fit_viewport')

        page.set_viewport_size({'width': 1440, 'height': 1000})
        page.goto('http://127.0.0.1:15173/chat/streaming')
        expect(page.get_by_text('生成中，引用随回答更新', exact=True)).to_be_visible()
        page.get_by_role('button', name='查看引用来源 1', exact=True).click()
        expect(drawer.locator('.rag-source.is-active')).to_contain_text('海工安全规范.pdf')
        page.keyboard.press('Escape')
        streaming = False
        page.reload()
        expect(page.get_by_role('button', name='引用来源（1）', exact=True)).to_be_visible()
        expect(page.get_by_text('生成中，引用随回答更新', exact=True)).to_have_count(0)
        report['checks'].append('streaming_source_state_and_terminal_history_keep_matching_citation')

        revoked = True
        page.goto('http://127.0.0.1:15173/chat/citations')
        expect(first.get_by_role('button', name='查看引用来源 1', exact=True)).to_have_count(0)
        expect(first).to_contain_text('部分来源已移除或无权访问')
        first.get_by_role('button', name='引用来源（0）', exact=True).click()
        expect(drawer).to_contain_text('本条回答暂无可用引用')
        expect(drawer).not_to_contain_text('海工安全规范.pdf')
        page.keyboard.press('Escape')
        page.goto('http://127.0.0.1:15173/chat/empty')
        expect(page.get_by_text('本轮未获得相关知识证据，回答可能需要更多资料。', exact=True)).to_be_visible()
        assert not errors, errors
        assert not unexpected, unexpected
        report['checks'].append('revoked_and_no_evidence_states_reveal_no_source_content_or_navigation')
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
