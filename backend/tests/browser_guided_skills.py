"""P1 pilot in Chromium, including approval recovery and actual connector output."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

from playwright.sync_api import expect

from tests.browser_project_workspaces import isolated_http, workbench
from tests.test_autonomous_tasks import get, work
from tests.test_chat_runs import configured
from tests.test_guided_skills import DOCUMENT, REPORT, model
from tests.test_local_directory_flow import invoke
from tests.test_project_workspace_execution import ok, space


def test_evidence_review_from_admin_to_chromium_and_connector(
        environment, isolated_http, workbench, owner_engine, monkeypatch, tmp_path):
    page, member = workbench
    admin, _, _, _ = configured(environment, 'api')
    private = page.context.browser.new_context()
    private.add_cookies([{'name': 'hg_refresh', 'value': admin.cookies['hg_refresh'],
        'domain': '127.0.0.1', 'path': '/api/v1/auth'}])
    management = private.new_page()
    management.goto(isolated_http + '/admin/agents-skills?tab=skills', wait_until='domcontentloaded')
    management.get_by_role('button', name='添加证据核对示例').click(timeout=15000)
    management.get_by_role('button', name='预览发布', exact=True).click()
    expect(management.get_by_text('规划执行 · 必需工具', exact=False)).to_be_visible()
    management.get_by_role('button', name='确认发布', exact=True).click()
    expect(management.get_by_text('发布 v1', exact=True)).to_be_visible()
    private.close()

    project_name = '报告核对设备验收'
    project = space(member, project_name)
    connector_url = f'/api/v1/workspaces/{project}/connector'
    ticket = ok(member.post(connector_url + '/pairing'))
    directory = tmp_path / '设备项目目录'
    directory.mkdir()
    device = tmp_path / '设备状态'
    invoke(device, 'pair', '--server', isolated_http, '--code', ticket['pairing_code'], '--folder', directory)
    invoke(device, 'run', '--once')
    contexts, outbound = model(monkeypatch, True)

    page.goto(isolated_http + '/', wait_until='domcontentloaded')
    page.locator('.ws-trigger').click()
    page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name=project_name, exact=True).click()
    textbox = page.get_by_role('textbox', name='输入内容', exact=True)
    textbox.fill('请生成载荷报告的证据核对表 /技术报告')
    expect(page.get_by_role('option', name='技术报告证据核对 发布 v1', exact=True)).to_be_visible()
    textbox.press('Enter')
    expect(textbox).to_have_value('请生成载荷报告的证据核对表 ')
    page.get_by_role('textbox', name='核对重点').fill('核对 24 kN 的出处')
    page.get_by_role('checkbox', name='允许申请公开资料检索').check()
    page.get_by_label('上传会话附件').set_input_files({
        'name': '载荷报告.txt', 'mimeType': 'text/plain', 'buffer': DOCUMENT.encode(),
    })
    expect(page.get_by_text('载荷报告.txt', exact=True)).to_be_visible()
    task_text = '请生成载荷报告的证据核对表'
    textbox.fill(task_text)
    submit = page.get_by_role('button', name='运行技术报告证据核对', exact=True)
    submissions = []

    def fail_first_submission(route):
        if route.request.method == 'POST':
            submissions.append(route.request.post_data_json)
            if len(submissions) == 1:
                route.fulfill(status=503, json={'error': {'message': '首次提交暂不可用'}})
                return
        route.fallback()

    def submitted(response):
        return response.url.endswith('/task-runs') and response.request.method == 'POST'

    page.route('**/task-runs', fail_first_submission)
    with page.expect_response(submitted) as rejected:
        submit.click()
    assert rejected.value.status == 503
    expect(page.get_by_text('首次提交暂不可用', exact=True)).to_be_visible()
    page.reload()
    expect(textbox).to_have_value(task_text)
    expect(page.get_by_role('textbox', name='核对重点')).to_have_value('核对 24 kN 的出处')
    expect(page.get_by_role('checkbox', name='允许申请公开资料检索')).to_be_checked()
    expect(page.get_by_text('载荷报告.txt', exact=True)).to_be_visible()
    with page.expect_response(submitted) as receipt:
        submit.click()
    assert receipt.value.status == 201, receipt.value.text()
    assert submissions[0] == submissions[1]
    ident = receipt.value.json()['id']
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(work, owner_engine).result(timeout=30)
        expect(page.get_by_role('group', name='工具调用许可')).to_be_visible(timeout=20000)
        page.reload()
        group = page.get_by_role('group', name='工具调用许可')
        expect(group).to_be_visible(timeout=20000)
        with page.expect_response(lambda res: res.url.endswith('/respond') and res.request.method == 'POST'):
            group.get_by_role('button', name='拒绝', exact=True).click()
        worker.submit(work, owner_engine).result(timeout=30)
    finished = get(member, ident)
    assert finished['status'] == 'completed', finished
    assert not outbound
    assert any(ctx['request']['skill_arguments']['focus'] == '核对 24 kN 的出处' for ctx in contexts)
    expect(page.locator('[aria-label="技能发布版本"]')).to_contain_text('发布 v1', timeout=20000)
    expect(page.locator('[aria-label="正式交付"]')).to_contain_text('甲板载荷核对.md')

    entry, = ok(member.get(f'/api/v1/workspaces/{project}/entries', params={'artifacts': True}))['items']
    path = directory / Path(entry['relative_path'])
    assert not path.exists()
    payload = member.get(f'/api/v1/files/{entry["file_id"]}/download').content
    invoke(device, 'run', '--once')
    assert path.read_bytes() == payload == REPORT.encode()
    assert sha256(payload).hexdigest() == finished['state']['artifacts'][0]['sha256']
    assert ok(member.get(connector_url))['binding']['pending_writes'] == 0
