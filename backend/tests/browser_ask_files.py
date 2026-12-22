from playwright.sync_api import expect, sync_playwright

from tests.browser_evidence_handoff import browser_app
from tests.test_ask_files import answer, record
from tests.test_chat_runs import configured, mocked


def test_attachment_acknowledgement_clears_only_the_submitted_draft(environment):
    _, client, _, conv = configured(environment, 'api')
    origin, serve, _, errors = browser_app(client)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={'width': 375, 'height': 812})
        page.route('**/*', serve)
        page.goto(origin + '/chat/' + conv)
        field = page.locator('#chat-input')
        field.fill('请读取附件')
        page.locator('input[type=file]').set_input_files({'name': '记录.txt', 'mimeType': 'text/plain', 'buffer': b'notes'})
        checkbox = page.get_by_role('checkbox', name='本次读取附件')
        expect(checkbox).not_to_be_checked()
        checkbox.check()
        # 分开投递接收回执和回答终态，模拟用户在生成途中编辑下一条草稿。
        page.evaluate("""() => {
          const fetchNormally = window.fetch.bind(window)
          window.fetch = (url, init) => {
            if (!String(url).endsWith('/runs')) return fetchNormally(url, init)
            return Promise.resolve(new Response(new ReadableStream({start(controller) {
              const send = e => controller.enqueue(new TextEncoder().encode('data: '+JSON.stringify(e)+'\\n\\n'))
              const base = {created_at: new Date().toISOString(), attachments: [], status: 'complete'}
              send({type:'started',run_id:'answer',model_name:'test',user_message:{
                ...base,id:'question',role:'user',content:'请读取附件'}})
              window.finishAnswer = () => {send({type:'completed',message:{
                ...base,id:'answer',role:'assistant',content:'已读'}});controller.close()}
            }}), {headers:{'Content-Type':'text/event-stream'}}))
          }
        }""")
        page.get_by_role('button', name='基于文件提问', exact=True).click()
        expect(field).to_have_value('')
        expect(page.locator('.draft-attachment')).to_have_count(0)
        expect(page.get_by_role('button', name='停止生成', exact=True).last).to_be_visible()
        field.fill('下一条问题')
        page.evaluate('window.finishAnswer()')
        expect(page.get_by_role('button', name='停止生成', exact=True)).to_have_count(0)
        expect(field).to_have_value('下一条问题')
        assert not errors
        browser.close()


def test_ask_file_draft_sources_and_delete(environment, monkeypatch):
    _, client, _, conv = configured(environment, 'api')
    mocked(monkeypatch, answer)
    origin, serve, _, errors = browser_app(client)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(15000)
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.route('**/*', serve)
        page.goto(origin + '/chat/' + conv)
        expect(page.get_by_role('button', name='系统设置', exact=True)).to_have_count(0)
        page.get_by_role('button', name='账号菜单', exact=True).click()
        page.get_by_role('menuitem', name='权限设置', exact=True).click()
        page.get_by_text('会话和文件空间', exact=True).click()
        page.get_by_role('button', name='保存设置').click()
        expect(page.get_by_text('附件设置已保存', exact=True)).to_be_visible()
        q = '现场记录的时长是什么？'
        field = page.locator('#chat-input')
        field.fill(q)
        ids = []
        for name, raw in [('现场.pdf', record('Group A was tested for 12 hours.')), ('损坏.pdf', b'broken')]:
            with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/files/chat-attachments')) as uploaded:
                page.locator('input[type=file]').set_input_files({'name': name, 'mimeType': 'application/pdf', 'buffer': raw})
            ids.append(uploaded.value.json()['id'])
        expect(page.get_by_role('button', name='保存附件', exact=True)).to_be_enabled()
        page.get_by_role('checkbox', name='本次读取附件').check()
        submit = page.get_by_role('button', name='基于文件提问', exact=True)
        submit.click()
        expect(page.get_by_role('alert').filter(has_text='损坏.pdf')).to_be_visible()
        expect(field).to_have_value(q)
        page.reload()
        expect(field).to_have_value(q)
        expect(page.get_by_role('button', name='移除附件 现场.pdf')).to_be_visible()
        page.get_by_role('button', name='移除附件 损坏.pdf').click()
        page.get_by_role('button', name='移除附件 现场.pdf').click()
        page.get_by_role('button', name='添加资料', exact=True).click()
        page.locator('[data-panel=files]').click()
        page.get_by_role('button', name='从文件空间选择').click()
        page.get_by_role('checkbox', name='选择附件 现场.pdf').click()
        page.get_by_role('button', name='确认选择').click()
        page.get_by_role('checkbox', name='本次读取附件').check()
        with page.expect_request(lambda req: req.method == 'POST' and req.url.endswith('/runs')) as asked:
            submit.click()
        assert asked.value.post_data_json['attachment_ids'] == ids[:1]
        source = page.get_by_role('button', name='查看附件原文 F2', exact=True)
        source.click()
        expect(page.locator('.ask-file-sources blockquote')).to_contain_text('12 hours')
        expect(field).to_have_value('')
        expect(page.get_by_role('button', name='下载原文件')).to_be_visible()
        page.get_by_role('button', name='用这些附件提问', exact=True).last.click()
        expect(field).to_have_value(q)
        expect(page.get_by_role('button', name='移除附件 现场.pdf')).to_be_visible()
        assert client.delete('/api/v1/files/' + ids[0]).is_success
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator('.ask-file-sources')).to_have_count(0)
        expect(page.get_by_text('附件已删除、版本改变或读取权限已撤回，此回答暂不可用。').last).to_be_visible()
        assert '12 hours' not in page.locator('body').inner_text()
        assert not errors
        browser.close()
