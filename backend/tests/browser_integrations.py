"""真实 Vue 构建与 FastAPI 共享隔离库，只替换第三方传输。"""

from pathlib import Path
from uuid import UUID

import pytest
from playwright.sync_api import expect
from sqlalchemy.orm import Session

from app.models.entities import Message
from app.models.tasks import TaskRun
from tests.browser_project_workspaces import isolated_http, workbench
from tests.test_autonomous_tasks import setup
from tests.test_integration_api import configure, link, remote, reply

__all__ = ['isolated_http', 'remote', 'workbench']  # 复用浏览器及受控外部传输夹具。


@pytest.fixture
def connected_source(environment, remote):
    admin, member, model, conv = setup(environment)
    configure(admin, approved_actions=['read'], model_ids=[model['id']])
    link(member)
    return conv, remote


def test_catalog_to_planning(connected_source, workbench, isolated_http, owner_engine):
    _, upstream = connected_source
    page, _ = workbench
    artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'tool-connections' / 'isolated'
    artifacts.mkdir(parents=True, exist_ok=True)
    errors = []
    page.on('pageerror', lambda _: errors.append('pageerror'))

    def button(name):
        return page.get_by_role('button', name=name, exact=True)

    page.goto(isolated_http + '/agents?tab=tools')
    expect(page.get_by_text('项目台账', exact=True).first).to_be_visible()
    expect(page.get_by_text('加载技能规程', exact=True)).to_have_count(0)
    expect(page.get_by_text('统计 CSV', exact=True)).to_be_visible()
    expect(button('去试试')).to_be_visible()
    page.screenshot(path=artifacts / 'tools.png', animations='disabled')
    button('去试试').click()
    dialog = page.locator('.sources')
    expect(dialog).to_be_visible()
    expect(button('切换到规划模式')).to_be_visible()
    button('切换到规划模式').click()
    dialog.locator('input').fill('A101')
    button('仅读取此资料').click()
    expect(dialog).to_contain_text('台账记录正文')
    page.screenshot(path=artifacts / 'preview.png', animations='disabled')
    button('用于本次任务').click()
    draft = page.get_by_role('textbox', name='输入内容', exact=True)
    expect(page.get_by_role('button', name='移除本次外部来源')).to_be_visible()
    draft.fill('从该记录中提取项目进展')
    with page.expect_response(
        lambda response: response.url.endswith('/task-runs') and response.request.method == 'POST'
    ) as result:
        button('规划并执行').click()
    assert result.value.status == 201
    run_id = result.value.json()['id']
    assert upstream.reads == ['A101', 'A101']
    with Session(owner_engine) as db:
        run = db.get(TaskRun, UUID(run_id))
        assert run.request.get('_integration') and not run.request.get('external_source')
        assert run.request['content'] == '从该记录中提取项目进展'
    button('查看本次使用的资料').click()
    expect(page.locator('.source-review')).to_contain_text('台账记录正文')
    assert upstream.reads == ['A101', 'A101']
    assert not errors


def test_preview_receipt_and_disabled_account(environment, remote, owner_engine, workbench, isolated_http):
    page, _ = workbench
    admin, member = environment.client('one_admin'), environment.client('one_member')
    configure(admin, approved_actions=['add'])
    link(member)
    ident = reply(member, environment.accounts['one_member'], owner_engine)
    with Session(owner_engine) as db:
        conv = db.get(Message, UUID(ident)).conversation_id
    page.goto(isolated_http + f'/chat/{conv}')

    def button(name):
        return page.get_by_role('button', name=name, exact=True)

    button('分享').click()
    button('通过连接器登记或发送').click()
    dialog = page.get_by_role('dialog').filter(has=page.locator('.write-form'))
    dialog.get_by_label('选择服务').select_option('ledger')
    dialog.get_by_label('选择操作').select_option('add')
    dialog.get_by_label('目标标识').fill('project-102')
    button('使用整条回复').click()
    button('预览操作').click()
    confirm = button('仅本次确认新增')
    expect(confirm).to_be_visible()
    expect(dialog).to_contain_text('项目组')
    expect(dialog).to_contain_text('台账用户')
    assert not remote.writes
    artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'tool-connections' / 'isolated'
    artifacts.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=artifacts / 'confirm.png', animations='disabled')
    confirm.click()
    expect(page.get_by_text('RECORD-1', exact=False).first).to_be_visible()
    assert len(remote.writes) == 1 and remote.writes[0]['content'] == '可转交的普通回复'
    configure(admin, enabled=False)
    page.goto(isolated_http + '/agents?tab=tools&view=mine')
    expect(page.get_by_text('已停用', exact=True)).to_be_visible()
    button('管理').click()
    expect(button('重新连接')).to_have_count(0)
    button('断开账号').click()
    button('确认断开').click()
    expect(page.get_by_text('已停用', exact=True)).to_have_count(0)
    button('操作记录').click()
    expect(page.get_by_text('RECORD-1', exact=False).first).to_be_visible()
    assert len(remote.writes) == 1
