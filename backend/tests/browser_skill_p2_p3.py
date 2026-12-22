"""Browser discovery preference and device-to-device CSV pilot."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep

from playwright.sync_api import expect

from app.workers import task_worker
from tests.browser_project_workspaces import isolated_http, workbench
from tests.test_autonomous_tasks import get, setup, work
from tests.test_expert_releases import ok
from tests.test_local_directory_flow import PACKAGE, invoke
from tests.test_project_workspace_execution import space
from tests.test_sandbox_csv import INPUT, OUTPUT, enable, sandbox_runner
from tests.test_skill_discovery import text_skill
from tests.test_skill_releases import publish


def test_member_can_opt_in_and_out_in_skill_center(environment, isolated_http, workbench):
    page, member = workbench
    admin = environment.client('one_admin')
    skill = text_skill(admin, 'local-load-review', '分析载荷与证据。', {'mode': 'suggested', 'terms': ['载荷核对']})
    publish(admin, skill)
    page.goto(isolated_http + '/agents?tab=skills', wait_until='domcontentloaded')
    page.get_by_role('button', name='查看local-load-review技能', exact=True).click()
    page.get_by_role('button', name='允许规划任务按需使用', exact=True).click()
    expect(page.get_by_role('button', name='关闭自动使用')).to_be_visible()
    assert ok(member.get(f'/api/v1/skills/{skill["id"]}'))['auto_enabled']
    page.reload()
    page.get_by_role('button', name='查看local-load-review技能', exact=True).click()
    page.get_by_role('button', name='关闭自动使用', exact=True).click()
    expect(page.get_by_role('button', name='允许规划任务按需使用')).to_be_visible()


def test_csv_device_input_and_formal_delivery(environment, isolated_http, workbench, owner_engine, sandbox_runner, tmp_path, monkeypatch):
    page, member = workbench
    admin, _, _, _ = setup(environment)
    enable(admin, owner_engine, environment)
    tool = next(item for item in ok(member.get('/api/v1/tools')) if item['key'] == 'csv_statistics')
    assert tool['direct_available']
    project_name = 'CSV 设备回传验收'
    project = space(member, project_name)
    connection = f'/api/v1/workspaces/{project}/connector'
    ticket = ok(member.post(connection + '/pairing'))
    folder = tmp_path / '目录'
    folder.mkdir()
    state = tmp_path / '设备'
    (folder / '读数.csv').write_bytes(INPUT.encode())
    # Use the packaged client in-process so the pairing ticket never enters argv.
    monkeypatch.syspath_prepend(str(PACKAGE))
    from workspace_connector import pair_directory
    pair_directory(state, isolated_http, ticket['pairing_code'], folder)
    invoke(state, 'run', '--once')

    page.goto(isolated_http + '/', wait_until='domcontentloaded')
    page.locator('.ws-trigger').click()
    page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name=project_name, exact=True).click()
    page.get_by_role('textbox', name='输入内容', exact=True).press('/')
    page.get_by_role('button', name='查看全部能力', exact=True).click()
    page.get_by_role('button', name='CSV 统计 工具', exact=True).click()
    page.get_by_role('combobox', name='CSV 来源').select_option(label='设备 · 读数.csv')
    destination = page.get_by_role('combobox', name='结果交付')
    expect(destination).to_have_value('server_only')
    destination.select_option('create_only')
    with page.expect_response(lambda res: res.url.endswith('/task-runs') and res.request.method == 'POST') as receipt:
        page.get_by_role('button', name='运行CSV 统计', exact=True).click()
    assert receipt.value.status == 201, receipt.value.text()
    ident = receipt.value.json()['id']

    def wait_and_work():
        deadline = monotonic() + 20
        while monotonic() < deadline:
            if asyncio.run(task_worker.process_one(owner_engine)):
                return
            sleep(.25)
        raise AssertionError('设备已同步，任务仍未重新入队')

    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(work, owner_engine).result(timeout=25)
        group = page.get_by_role('group', name='工具调用许可')
        expect(group.get_by_text('无网络', exact=False)).to_be_visible(timeout=20000)
        expect(group).to_contain_text('同名时另存')
        expect(group.get_by_text('本任务允许此工具')).to_have_count(0)
        with page.expect_response(lambda res: res.url.endswith('/respond') and res.request.method == 'POST'):
            group.get_by_role('button', name='仅允许这次', exact=True).click()
        worker.submit(work, owner_engine).result(timeout=25)
        invoke(state, 'run', '--once')
        worker.submit(wait_and_work).result(timeout=45)
    expect(page.get_by_label('正式交付')).to_contain_text('统计摘要.csv', timeout=20000)
    finished = get(member, ident)
    assert finished['status'] == 'completed', finished['last_error_code']
    output, = ok(member.get(f'/api/v1/workspaces/{project}/entries', params={'artifacts': True}))['items']
    file = folder / Path(output['relative_path'])
    assert not file.exists()
    for _ in range(2):
        invoke(state, 'run', '--once')
    assert file.read_bytes() == OUTPUT
    assert len(list(folder.rglob('统计摘要*.csv'))) == 1
    assert ok(member.get(connection))['binding']['pending_writes'] == 0
    assert get(member, ident)['sandbox']['delivery_status'] == 'synced'
