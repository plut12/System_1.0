"""会话工具栏真实 API 浏览器验收，使用隔离组织与临时账号，不调用远程模型。"""
import json
import re
from pathlib import Path
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment

artifacts = Path(__file__).resolve().parents[2] / 'artifacts'
artifacts.mkdir(exist_ok=True)
report = {'mode': 'real_api_postgres_minio_isolated_org', 'result': 'running', 'checks': []}
errors = []
engine = create_engine(get_settings().migration_database_url, hide_parameters=True, connect_args={'connect_timeout': 5})
password = 'Composer-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=15,
                   headers={'Origin': 'http://127.0.0.1:15173'})


# 为当前隔离账号建立 HTTP 认证头，后续请求仍走真实权限检查。
def login_api(account):
    response = api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug})
    response.raise_for_status()
    api.headers['Authorization'] = 'Bearer ' + response.json()['access_token']


# 要求当前测试请求成功并解析 JSON，不吞掉接口错误。
def require(response):
    response.raise_for_status()
    return response.json()


# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name):
    report['checks'].append(name)


# 打开统一添加菜单并以点击或桌面悬浮进入指定分类。
def open_add(page, name, hover=False):
    page.get_by_role('button', name='添加资料', exact=True).click()
    item = page.get_by_role('menuitem', name=name, exact=True)
    item.hover() if hover else item.click()


# 经添加文件分类打开文件空间选择器，保持与用户真实路径一致。
def open_files(page):
    open_add(page, '添加文件')
    page.get_by_role('button', name='从文件空间选择', exact=True).click()


try:
    env = next(fixture)
    admin, member = env.accounts['one_admin'], env.accounts['one_member']
    login_api(admin)
    base = {'model_type': 'chat', 'provider': 'ollama', 'base_url': 'http://model.example.test', 'model_name': 'qwen-test'}
    default = require(api.post('/model-configs', json={**base, 'name': '项目问答 Qwen', 'is_default': True}))
    alternate = require(api.post('/model-configs', json={**base, 'name': '资料整理 API', 'provider': 'api', 'api_key': 'browser-secret-must-not-render'}))
    require(api.post('/model-configs', json={**base, 'name': '嵌入模型不可选', 'model_type': 'embedding'}))
    private = require(api.post('/files', files={'file': ('管理员私有资料.txt', b'private', 'text/plain')}))
    login_api(member)
    existing = require(api.post('/files', files={'file': ('已有项目资料.txt', b'project files', 'text/plain')}))
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce')
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 将浏览器认证请求指向隔离组织，账号和密码仍由正常登录接口校验。
        def org_login(route):
            data = route.request.post_data_json
            data['org_slug'] = member.org_slug
            route.continue_(post_data=json.dumps(data))
        page.route('**/api/v1/auth/login', org_login)
        try:
            page.goto('http://127.0.0.1:15173', timeout=60000)
            page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(member.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            page.wait_for_url('http://127.0.0.1:15173/', timeout=60000)
            page.wait_for_load_state('networkidle')
            expect(page.locator('.chat-composer')).to_be_visible()
            page.screenshot(path=str(artifacts / 'composer-home.png'), full_page=True)
            assert page.locator('.chat-composer-toolbar').count() == 1
            check('toolbar_inside_composer')
            # 连续新建的空会话仍可进入和设置，但不能出现在历史列表或分页总数中。
            for _ in range(3):
                with page.expect_response(lambda response: response.url.endswith('/conversations') and response.request.method == 'POST') as created:
                    page.get_by_role('button', name='新建会话', exact=False).click()
                ident = created.value.json()['id']
                page.wait_for_url(f'http://127.0.0.1:15173/chat/{ident}')
                expect(page.locator('.desktop-sidebar .history-item')).to_have_count(0)
                assert require(api.get('/conversations'))['total'] == 0
            page.wait_for_load_state('networkidle')
            current = page.url.rsplit('/', 1)[1]
            check('repeated_new_empty_conversations_do_not_enter_history_or_total')
            expect(page.locator('.composer-model-select')).to_contain_text('项目问答 Qwen')
            page.screenshot(path=str(artifacts / 'composer-empty-conversation.png'), full_page=True)
            check('member_default_model_loaded')
            page.locator('.composer-model-select').click()
            expect(page.locator('.n-base-select-option').filter(has_text='资料整理 API')).to_be_visible()
            assert page.get_by_text('嵌入模型不可选', exact=True).count() == 0
            page.screenshot(path=str(artifacts / 'composer-model-picker.png'), full_page=True)
            # 只匹配保存会话模型选择的 PATCH 响应，防止等待到无关列表请求。
            with page.expect_response(lambda response: response.url.endswith('/model') and response.request.method == 'PATCH') as changed:
                page.locator('.n-base-select-option').filter(has_text='资料整理 API').click()
            assert changed.value.status == 200
            assert require(api.get(f'/conversations/{current}'))['model_config_id'] == alternate['id']
            check('member_selects_chat_model_without_manage_permission')
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.composer-model-select')).to_contain_text('资料整理 API')
            expect(page.locator('.desktop-sidebar .history-item')).to_have_count(0)
            check('empty_conversation_settings_restore_on_refresh_without_history_entry')
            assert 'browser-secret-must-not-render' not in page.content()
            check('selection_restored_without_credentials')
            expect(page.locator('.composer-tools .composer-add')).to_have_count(1)
            expect(page.locator('.composer-tools .composer-mode-context')).to_have_count(1)
            expect(page.get_by_role('button', name='附件', exact=True)).to_have_count(0)
            open_add(page, '使用知识库')
            knowledge = page.get_by_role('dialog', name='选择知识库', exact=True)
            expect(knowledge).to_be_visible()
            expect(knowledge.get_by_text('暂无可用知识库', exact=True)).to_be_visible()
            expect(knowledge.get_by_text('管理知识库', exact=True)).to_be_visible()
            page.screenshot(path=str(artifacts / 'composer-knowledge.png'), full_page=True)
            page.keyboard.press('Escape')
            expect(knowledge).not_to_be_visible()
            check('knowledge_entry_has_real_empty_state')
            open_add(page, '添加文件', hover=True)
            with page.expect_file_chooser() as chooser:
                page.get_by_role('button', name='从电脑上传', exact=True).click()
            chooser.value.set_files([
                {'name': '海工设计说明.txt', 'mimeType': 'text/plain', 'buffer': b'engineering specification'},
                {'name': '作业清单.txt', 'mimeType': 'text/plain', 'buffer': b'work list'},
            ])
            expect(page.locator('.draft-attachment')).to_have_count(2)
            expect(page.locator('.upload-progress')).to_have_count(0)
            check('multiple_attachments_uploaded_to_minio')
            open_files(page)
            picker = page.get_by_role('dialog').filter(has_text='从文件空间选择')
            expect(picker).to_be_visible()
            expect(picker.get_by_text(existing['name'], exact=True)).to_be_visible()
            assert picker.get_by_text(private['name'], exact=True).count() == 0
            picker.get_by_role('checkbox', name='选择附件 ' + existing['name'], exact=True).check()
            page.screenshot(path=str(artifacts / 'composer-file-picker.png'), full_page=True)
            picker.get_by_role('button', name='确认选择', exact=True).click()
            expect(page.locator('.draft-attachment')).to_have_count(3)
            check('authorized_file_selection')
            page.get_by_role('button', name='移除附件 作业清单.txt', exact=True).click()
            expect(page.locator('.draft-attachment')).to_have_count(2)
            assert any(file['name'] == '作业清单.txt' and file['status'] == 'ready' for file in require(api.get('/files'))['items'])
            check('remove_attachment_keeps_original_file')
            page.get_by_role('textbox', name='输入内容', exact=True).fill('请保留本次海工项目的设计说明和参考资料。')
            expect(page.locator('.desktop-sidebar .history-item')).to_have_count(0)
            page.screenshot(path=str(artifacts / 'composer-with-attachments.png'), full_page=True)
            page.get_by_role('button', name='保存到会话', exact=True).click()
            expect(page.locator('.message-item')).to_have_count(1)
            expect(page.locator('.message-attachment')).to_have_count(2)
            expect(page.locator('.draft-attachment')).to_have_count(0)
            expect(page.locator(f'.desktop-sidebar .history-item[href="/chat/{current}"]')).to_have_count(1)
            assert require(api.get('/conversations'))['total'] == 1
            check('first_saved_user_message_immediately_adds_exactly_one_history_entry')
            check('message_and_attachment_relationship_saved')
            with page.expect_download() as downloaded:
                page.get_by_role('button', name='下载附件 海工设计说明.txt', exact=True).click()
            assert Path(downloaded.value.path()).read_bytes() == b'engineering specification'
            check('message_attachment_real_download')
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.message-attachment')).to_have_count(2)
            check('attachment_history_restored')
            open_files(page)
            picker.get_by_role('checkbox', name='选择附件 ' + existing['name'], exact=True).check()
            picker.get_by_role('button', name='确认选择', exact=True).click()
            expect(page.locator('.n-modal-body-wrapper')).to_have_count(0)
            expect(page.get_by_role('button', name='保存到会话', exact=True)).to_be_enabled()
            text_input = page.get_by_role('textbox', name='输入内容', exact=True)
            text_input.focus()
            expect(text_input).to_be_focused()
            text_input.press('Control+Enter')
            expect(page.locator('.message-item')).to_have_count(2)
            check('attachment_only_message_with_keyboard_submit')
            page.set_viewport_size({'width': 390, 'height': 844})
            page.wait_for_load_state('networkidle')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            expect(page.get_by_role('button', name='添加资料', exact=True)).to_be_in_viewport()
            expect(page.get_by_role('button', name='发送消息', exact=True)).to_be_in_viewport()
            page.screenshot(path=str(artifacts / 'composer-mobile.png'), full_page=True)
            check('390px_toolbar_and_no_overflow')
            open_files(page)
            expect(picker).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(artifacts / 'composer-mobile-files.png'), full_page=True)
            picker.get_by_role('button', name='取消', exact=True).click()
            expect(page.locator('.n-modal-body-wrapper')).to_have_count(0)
            check('mobile_attachment_picker')
            page.set_viewport_size({'width': 320, 'height': 720})
            page.wait_for_function('document.documentElement.scrollWidth <= innerWidth', timeout=5000)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            expect(page.get_by_role('button', name='发送消息', exact=True)).to_be_in_viewport()
            check('320px_toolbar_wraps')
            page.get_by_role('button', name='重命名会话', exact=True).click()
            page.get_by_placeholder('会话标题').fill('会话工具栏验收')
            page.get_by_role('button', name='保存', exact=True).click()
            expect(page.locator('.conversation-header h2')).to_have_text('会话工具栏验收')
            expect(page.locator('.n-modal-body-wrapper')).to_have_count(0)
            check('rename_updates_current_conversation_detail')
            login_api(admin)
            require(api.patch('/model-configs/' + alternate['id'], json={**alternate, 'is_enabled': False}))
            page.locator('.composer-model-select').click()
            expect(page.get_by_text('所选模型已不可用，请重新选择。', exact=True)).to_be_visible()
            page.get_by_role('combobox', name='选择对话模型', exact=True).press('Escape')
            check('disabled_selected_model_is_not_silently_replaced')
            page.get_by_role('button', name='归档会话', exact=True).click()
            page.get_by_role('button', name='归档', exact=True).click()
            expect(page.locator('.chat-welcome')).to_be_visible()
            check('archive_returns_to_workspace')
            page.set_viewport_size({'width': 1440, 'height': 960})
            add = page.get_by_role('button', name='添加资料', exact=True)
            add.hover()
            expect(page.get_by_text('可添加文件、切换模式、选择专家、Skill、使用知识库', exact=True)).to_be_visible()
            add.click()
            expect(page.get_by_role('menu', name='添加内容')).to_be_visible()
            assert page.locator('.composer-add-menu-list').evaluate('(el) => getComputedStyle(el).backgroundColor') == 'rgb(255, 255, 255)'
            page.get_by_role('menuitem', name='选择专家', exact=True).hover()
            experts = page.get_by_role('dialog', name='选择专家', exact=True)
            expect(experts.get_by_role('option', name='召唤文稿生成')).to_be_visible()
            experts.get_by_role('textbox', name='搜索对话专家').fill('不存在的专家')
            expect(experts.get_by_text('没有找到匹配的专家。', exact=True)).to_be_visible()
            experts.get_by_role('textbox', name='搜索对话专家').fill('文稿')
            page.screenshot(path=str(artifacts / 'composer-unified-experts.png'), full_page=True)
            page.keyboard.press('Escape')
            expect(experts).not_to_be_visible()
            check('single_add_tooltip_hover_submenus_white_theme_and_expert_search')
            add.focus(); page.keyboard.press('ArrowDown')
            expect(page.get_by_role('menuitem', name='添加文件', exact=True)).to_be_focused()
            page.keyboard.press('ArrowDown')
            expect(page.get_by_role('menuitem', name='选择模式', exact=True)).to_be_focused()
            page.keyboard.press('ArrowDown'); page.keyboard.press('ArrowRight')
            expect(experts.get_by_role('textbox', name='搜索对话专家')).to_be_focused()
            page.keyboard.press('Escape'); expect(add).to_be_focused()
            check('keyboard_menu_navigation_and_escape_focus')
            for width in (390, 320):
                page.set_viewport_size({'width': width, 'height': 844})
                open_add(page, '选择 Skill')
                expect(page.get_by_role('dialog', name='选择 Skill')).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.get_by_role('button', name='返回添加菜单', exact=True).click()
                expect(page.get_by_role('menu', name='添加内容')).to_be_visible()
                page.keyboard.press('Escape')
            check('mobile_submenu_back_and_no_overflow')
            page.set_viewport_size({'width': 1440, 'height': 960})
            text = '请帮我起草海工项目阶段汇报，并列出待核实事项。'
            page.get_by_role('textbox', name='输入内容', exact=True).fill(text)
            open_add(page, '选择专家')
            source_url = page.url
            before = require(api.get('/conversations'))['total']
            page.get_by_role('button', name='浏览全部专家', exact=True).click()
            picker = page.get_by_role('dialog', name='选择专家', exact=True)
            expect(picker.get_by_role('radio', name='选择专家 文稿生成', exact=True)).to_be_visible()
            assert page.url == source_url
            expect(picker.get_by_role('button', name='确认选择', exact=True)).to_be_disabled()
            picker.get_by_role('textbox', name='搜索全部专家').fill('不存在的专家')
            expect(picker.get_by_text('没有找到匹配的专家', exact=True)).to_be_visible()
            picker.get_by_role('textbox', name='搜索全部专家').fill('文稿')
            expect(picker.get_by_role('radio')).to_have_count(1)
            picker.locator('.expert-picker-card').filter(has_text='文稿生成').click()
            expect(picker.get_by_role('button', name='确认选择', exact=True)).to_be_enabled()
            picker.get_by_role('button', name='取消', exact=True).click()
            expect(picker).to_have_count(0)
            expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value(text)
            assert require(api.get('/conversations'))['total'] == before and page.url == source_url
            check('browse_all_experts_modal_cancel_preserves_route_draft_and_history')
            open_add(page, '选择专家')
            page.get_by_role('button', name='浏览全部专家', exact=True).click()
            picker.locator('.expert-picker-card').filter(has_text='文稿生成').click()
            page.screenshot(path=str(artifacts / 'composer-expert-picker.png'), full_page=True)
            picker.get_by_role('button', name='确认选择', exact=True).click()
            expect(page.locator('.agent-chat')).to_be_visible()
            expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value(text)
            expect(page.locator('.composer-agent-context')).to_contain_text('文稿生成')
            page.get_by_role('button', name='添加资料', exact=True).click()
            expect(page.get_by_role('menuitem', name='选择模式', exact=True)).to_be_disabled()
            page.keyboard.press('Escape')
            login_api(member)
            chosen = page.url.rsplit('/', 1)[-1]
            assert require(api.get('/conversations/' + chosen))['agent_key'] == 'manuscript'
            assert require(api.get('/agents/runs', params={'conversation_id': chosen}))['total'] == 0
            assert require(api.get('/conversations'))['total'] == before
            expect(page.locator(f'.desktop-sidebar .history-item[href="/chat/{chosen}"]')).to_have_count(0)
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.agent-chat')).to_be_visible()
            expect(page.locator('.composer-agent-context')).to_contain_text('文稿生成')
            expect(page.locator(f'.desktop-sidebar .history-item[href="/chat/{chosen}"]')).to_have_count(0)
            check('selected_expert_without_submitted_question_stays_out_of_history_after_refresh')
            page.screenshot(path=str(artifacts / 'composer-unified-agent-draft.png'), full_page=True)
            check('expert_selection_creates_bound_conversation_preserves_draft_without_run')
            assert not errors, errors
            check('no_javascript_page_errors')
            report['result'] = 'passed'
        except Exception:
            page.screenshot(path=str(artifacts / 'composer-failure.png'), full_page=True)
            raise
        finally:
            browser.close()
except Exception:
    report['result'] = 'failed'
    raise
finally:
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
    (artifacts / 'conversation-composer-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
