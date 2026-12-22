"""通过浏览器和测试数据库验证问答证据交接、失败恢复及向专家提交附件的流程。

先构建前端，再用 pytest 执行；浏览器请求使用夹具启动的应用及数据库。
"""
from concurrent.futures import ThreadPoolExecutor
import mimetypes
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tests.test_evidence_handoffs import cited as cited
from tests.test_rag_pipeline import setup_rag as setup_rag


# 将已构建的前端与测试 API 接到同一个浏览器场景，并收集回执与异常。
def browser_app(client):
    build = Path(__file__).resolve().parents[2] / 'frontend' / 'dist'
    assert (build / 'index.html').is_file()
    origin = 'http://127.0.0.1:18765'
    receipts, errors = [], []
    # 按 URL 将页面请求分派给静态资源或测试接口。
    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        assert url.netloc == '127.0.0.1:18765'
        if url.path.startswith('/api/v1/'):
            path = url.path + ('?' + url.query if url.query else '')
            headers = {'content-type': request.headers['content-type']} if 'content-type' in request.headers else {}
            response = client.request(request.method, path, content=request.post_data_buffer, headers=headers)
            if request.method == 'POST' and url.path.endswith('/handoffs') and response.status_code == 201:
                receipts.append(response.json())
                if len(receipts) == 1:
                    route.abort('failed')
                    return
            route.fulfill(status=response.status_code, body=response.content,
                          content_type=response.headers.get('content-type', 'application/json'))
        else:
            asset = (build / url.path.lstrip('/')).resolve()
            assert asset.is_relative_to(build.resolve())
            asset = asset if asset.is_file() else build / 'index.html'
            route.fulfill(body=asset.read_bytes(), content_type=mimetypes.guess_type(asset.name)[0] or 'application/octet-stream')

    return origin, serve, receipts, errors


# 验证浏览器能恢复证据移交状态，并随下一次提交绑定选中的附件。
def test_browser_handoff_recovery_and_attachment_submission(cited):
    client, _, _, _, conv, citations, _ = cited
    origin, serve, receipts, errors = browser_app(client)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(12000)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/*', serve)
        page.goto(origin + '/chat/' + conv)
        page.get_by_role('button', name='用这些依据生成规划报告').click()
        expect(page.get_by_role('checkbox', checked=True)).to_have_count(2)
        page.get_by_role('button', name='创建规划报告').click()
        expect(page.locator('[role="alert"]').last).to_be_visible()
        page.reload()
        page.get_by_role('button', name='用这些依据生成规划报告').click()
        page.get_by_role('button', name='打开上次已创建的报告').click()
        expect(page).to_have_url(origin + '/chat/' + receipts[0]['conversation_id'])
        assert len(receipts) == 1
        expect(page.get_by_text('知识引文 · 已选择 2 条', exact=False)).to_be_visible()

        page.get_by_role('button', name='核对原文').click()
        for source in citations:
            expect(page.get_by_text(source['text'], exact=True)).to_be_visible()
        page.get_by_role('button', name='收起引文').click()

        # 另开普通规划任务，分别覆盖仅保存和分析两类动作。
        model = client.get('/api/v1/conversations/' + conv).json()['model_config_id']
        plan = client.post('/api/v1/conversations', json={'chat_mode': 'plan', 'model_config_id': model}).json()['id']
        page.goto(origin + '/chat/' + plan)
        for save_only in [True, False]:
            if save_only:
                page.locator('#chat-input').fill('根据原件说明适用条件')
                expect(page.get_by_role('button', name='规划并执行', exact=True)).to_be_enabled()
                page.locator('input[type="file"]').set_input_files(
                    {'name': '原件.txt', 'mimeType': 'text/plain', 'buffer': '局部样本。'.encode()})
            else:
                page.get_by_role('button', name='用这些附件重新拟定任务').click()
            page.locator('#chat-input').fill('根据原件说明适用条件')
            button = '仅保存到会话' if save_only else '用所选文件规划'
            endpoint = '/messages' if save_only else '/task-runs'
            with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith(endpoint)) as sent:
                page.get_by_role('button', name=button, exact=True).click()
            assert sent.value.status == 201
            assert len(sent.value.request.post_data_json['attachment_ids']) == 1
            expect(page.locator('#chat-input')).to_have_value('')
            if not save_only:
                assert client.post('/api/v1/task-runs/' + sent.value.json()['id'] + '/cancel').is_success
        assert not errors, errors
        browser.close()


# 验证学术移交回执及专家提交时保留的附件。
def test_academic_receipt_and_expert_attachments(cited, environment, owner_engine, monkeypatch):
    from tests.test_academic_handoff import marine_template, complete_fields, deliver, model_output
    from tests.test_chat_runs import mocked
    from tests.test_knowledge_access import share
    from tests.test_workbuddy_attachments import pdf_bytes
    from tests.test_workbuddy_runtime import expert_conversation, import_archive, team_archive
    client, owner, kb, _, conv, _, _ = cited
    marine_template(client, environment.org_ids[0], owner_engine)
    origin, serve, receipts, errors = browser_app(client)
    model = {'id': client.get('/api/v1/conversations/' + conv).json()['model_config_id']}
    short = expert_conversation(client, model, 'manuscript')
    package = import_archive(client, team_archive(), 'transfer-test')
    expert = next(a['key'] for a in package['agents'] if a['source_name'] == 'lead')
    imported = expert_conversation(client, model, expert)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(15000)
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.route('**/*', serve)
        page.goto(origin + '/chat/' + conv)
        page.get_by_role('button', name='用这些依据开始学术写作').click()
        expect(page.get_by_role('checkbox', checked=True)).to_have_count(2)
        keep = page.get_by_role('checkbox', checked=True).first.input_value().split('/')[-1]
        page.get_by_role('checkbox', checked=True).last.uncheck()
        page.get_by_role('button', name='创建写作项目').click()
        expect(page.locator('[role="alert"]').last).to_be_visible()
        page.reload()
        page.get_by_role('button', name='用这些依据开始学术写作').click()
        page.get_by_role('button', name='打开上次已创建的写作项目').click()
        expect(page).to_have_url(origin + '/chat/' + receipts[0]['conversation_id'])
        page.get_by_role('button', name='根据选定片段准备提纲').click()
        assert len(receipts) == 1
        project_path = '/api/v1/academic/projects/' + receipts[0]['project_id']
        draft = client.get(project_path).json()
        assert len(draft['sources']) == 1 and not draft['run']
        selected = client.get(project_path + '/sources/' + draft['sources'][0]['id']).json()['passages']
        assert [p['chunk_id'] for p in selected] == [keep]
        with monkeypatch.context() as controlled:
            mocked(controlled, model_output)
            with ThreadPoolExecutor(1) as worker:
                worker.submit(deliver, client, complete_fields(client, project_path, draft), model, owner_engine).result()
        page.reload()
        chapter = page.locator('details.academic-chat-section').first
        chapter.locator('summary').click()
        chapter.locator('button.academic-citation').first.click()
        card = page.locator('.academic-evidence-selected')
        card.get_by_role('button', name='核对所选原文').click()
        original = card.locator('blockquote[aria-label="选定片段原文"]')
        expect(original).to_be_visible()
        assert original.inner_text() == selected[0]['text'] and '未选尾部' not in original.inner_text()
        share(owner, kb, [])
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator('details.academic-chat-section')).to_have_count(0)
        expect(original).to_have_count(0)

        client.put('/api/v1/auth/me/attachment-preferences', json={'chat_upload_to_space': True, 'chat_read_attachments': False}).raise_for_status()
        page.goto(origin + '/chat/' + short)
        page.locator('#chat-input').fill('按原附件核查试验条件')
        with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/files/chat-attachments')) as upload:
            page.locator('input[type=file]').set_input_files({'name': '现场记录.pdf', 'mimeType': 'application/pdf', 'buffer': pdf_bytes()})
        file_id = upload.value.json()['id']
        page.get_by_role('button', name='改用学术写作并带入文件').click()
        expect(page.locator('#chat-input')).to_have_value('按原附件核查试验条件')
        page.get_by_role('button', name='海工研究与技术报告', exact=False).click()
        with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/attachments')) as added:
            page.get_by_role('button', name='加入本项目材料').click()
        assert added.value.status == 200, added.value.text()
        assert [s['file_id'] for s in added.value.json()['sources']] == [file_id]
        assert not added.value.json()['run']
        expect(page.locator('#chat-input')).to_have_value('按原附件核查试验条件')

        # 通过资料菜单选择原始文件，使后续断言能核对实际附件绑定。
        def select_original():
            page.get_by_role('button', name='添加资料', exact=True).click()
            page.locator('[data-panel=files]').click()
            page.get_by_role('button', name='从文件空间选择').click()
            page.get_by_role('checkbox', name='选择附件 现场记录.pdf').click()
            page.get_by_role('button', name='确认选择').click()

        plan = client.post('/api/v1/conversations', json={'chat_mode': 'plan', 'model_config_id': model['id']}).json()['id']
        for conversation, label, endpoint in [(imported, '交给该专家分析', '/task-runs'),
                (conv, '保存附件', '/messages'), (plan, '用所选文件规划', '/task-runs')]:
            page.goto(origin + '/chat/' + conversation)
            select_original()
            page.locator('#chat-input').fill('保存现场记录' if conversation == conv else '依据现场记录分析')
            with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith(endpoint)) as sent:
                page.get_by_role('button', name=label, exact=True).click()
            assert sent.value.status == 201, sent.value.text()
            assert sent.value.request.post_data_json['attachment_ids'] == [file_id]
            if endpoint == '/task-runs':
                assert client.post('/api/v1/task-runs/' + sent.value.json()['id'] + '/cancel').is_success
        assert not errors, errors
        browser.close()
