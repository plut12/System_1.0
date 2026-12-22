"""专家更换/移除的真实Vue交互：受控API，不调用模型或修改用户数据。"""
import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'expert-selection-controls'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'mode': 'real_vue_controlled_api', 'checks': []}
now = '2026-10-27T03:00:00Z'
models = [{'id': f'model-{i}', 'name': f'模型{i}', 'model_name': f'fixture-{i}', 'provider': 'api',
           'is_default': i == 1, 'is_available': True} for i in (1, 2)]
agents = [{'id': key, 'key': key, 'name': name, 'subtitle': '写作专家', 'description': '根据提供的资料完成写作',
           'category': '学术写作', 'tags': [], 'icon': 'file', 'examples': [], 'version': 1,
           'executor_key': executor, 'enabled': True} for key, name, executor in [
               ('academic-paper', '聊刊论文', 'academic_paper'),
               ('academic-review', '综述专家', 'academic_review'),
               ('manuscript', '文稿生成', 'manuscript')]]
templates = [{'id': task, 'version_id': task + '-v1', 'key': task, 'name': name, 'task': task, 'version': 1,
              'description': '从已提供资料开始写作', 'language': 'zh', 'format': 'word', 'fields': [],
              'sections': [], 'requires_sources': False, 'target_length': 6000, 'available': True}
             for task, name in [('paper', '研究论文初稿'), ('review', '文献综述')]]
chats = {key: {'id': key, 'title': title, 'agent_key': agent, 'chat_mode': 'ask', 'skill_id': None,
              'model_config_id': 'model-1', 'selected_model': models[0], 'selected_skill': None,
              'knowledge_base_ids': [], 'created_at': now, 'updated_at': now}
         for key, title, agent in [('paper', '原论文会话', 'academic-paper'), ('review', '原综述会话', 'academic-review'),
                                   ('manuscript', '原文稿会话', 'manuscript'), ('plain', '普通问答', None),
                                   ('active', '运行中的文稿', 'manuscript')]}
project = {'id': 'project-paper', 'conversation_id': 'paper', 'agent_key': 'academic-paper', 'title': '原有项目',
           'template_version_id': 'paper-v1', 'template': templates[0], 'fields': {}, 'target_length': 6000,
           'state': 'draft', 'revision': 1, 'document_revision': 0, 'sources': [{'id': 'source-1', 'included': True},
             {'id': 'source-2', 'included': True}], 'synthesis': {'evidence_ids': []}, 'outline': {},
           'outline_confirmed': False, 'document': None, 'document_stale': False, 'run': None,
           'review': {'summary': ''}, 'versions': [], 'exports': []}
original_project = copy.deepcopy(project)
active_run = {'run_id': 'active-run', 'agent_key': 'manuscript', 'agent_name': '文稿生成', 'agent_id': 'manuscript',
              'conversation_id': 'active', 'status': 'running', 'title': '运行中的任务', 'stage': 'draft',
              'stage_label': '正在起草', 'created_at': now, 'event_sequence': 0, 'model_name': 'fixture',
              'model_config_id': 'model-1', 'brief': {'requirements': '请继续写作'}, 'steps': [], 'artifacts': [],
              'document_markdown': '', 'review': [], 'can_retry': False}
state = {'fail': False, 'hold': False}
attempts, created, held, unexpected, errors, run_calls, uploads = [], [], [], [], [], [], []


# 按请求模拟专家、会话及其绑定状态，让页面操作可重复。
def handle(route):
    parts = urlsplit(route.request.url)
    path, method = parts.path.removeprefix('/api/v1'), route.request.method
    query = parse_qs(parts.query)
    if path == '/auth/refresh':
        result = {'access_token': 'expert-controls-fixture'}
    elif path == '/auth/me':
        result = {'id': 'user', 'membership_id': 'member', 'username': 'fixture', 'display_name': '项目成员',
                  'org': {'id': 'org', 'name': '海工项目组'}, 'is_system_admin': False,
                  'permissions': ['chat:use', 'agents:use', 'skills:use', 'files:read', 'files:write']}
    elif path == '/conversations/activity':
        result = {'items': []}
    elif path == '/conversations/options':
        result = {'models': models, 'skills': [], 'knowledge': {'available': False, 'items': []},
                  'max_attachments': 10, 'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/agents/catalog':
        result = {'items': agents}
    elif path == '/capability-library':
        result = {'items': []}
    elif path == '/agents/manuscript/options':
        key = query.get('agent_key', ['manuscript'])[0]
        agent = next(item for item in agents if item['key'] == key)
        result = {'agent_key': key, 'agent_name': agent['name'], 'executor_key': agent['executor_key'],
                  'agent_enabled': True, 'agent_version_id': key + '-v1', 'version': 1, 'models': models,
                  'kinds': [], 'worker_online': True, 'export_ready': True, 'can_create': True}
    elif path == '/academic/templates':
        result = {'items': templates}
    elif path.startswith('/academic/conversations/'):
        result = {'project': project if path.endswith('/paper') else None}
    elif path == '/agents/runs':
        rows = [active_run] if query.get('conversation_id') == ['active'] else []
        result = {'items': rows, 'total': len(rows), 'page': 1, 'page_size': 20}
    elif path.startswith('/agents/runs/active-run'):
        if path.endswith('/events'):
            route.fulfill(body='', content_type='text/event-stream')
            return
        result = active_run
    elif method == 'POST' and path.endswith('/runs'):
        run_calls.append(path)
        route.fulfill(status=500, json={'error': {'code': 'NO_MODEL', 'message': '不应自动运行'}})
        return
    elif path == '/files/chat-attachments' and method == 'POST':
        result = {'id': f'upload-{len(uploads)}', 'name': '待发送材料.txt', 'size_bytes': 12, 'status': 'ready'}
        uploads.append(result)
    elif path == '/conversations':
        if method == 'POST':
            data = route.request.post_data_json
            attempts.append(data)
            if state['fail']:
                state['fail'] = False
                route.fulfill(status=503, json={'error': {'code': 'CREATE_UNAVAILABLE', 'message': '创建暂不可用，请重试'}})
                return
            result = {**chats['plain'], **data, 'id': f'created-{len(created)}'}
            created.append(result)
            chats[result['id']] = result
            if state['hold']:
                held.append((route, result))
                return
        else:
            result = {'items': [item for key, item in chats.items() if not key.startswith('created-')],
                      'total': 5, 'page': 1, 'page_size': 30}
    elif path.startswith('/conversations/'):
        key = path.split('/')[2]
        if path.endswith('/messages'):
            rows = [{'id': key + '-old', 'role': 'assistant', 'content': '原有内容保留在本会话',
                     'status': 'complete', 'created_at': now, 'attachments': [], 'run': {}}] if key == 'paper' else []
            result = {'items': rows, 'total': len(rows), 'page': 1, 'page_size': 50}
        elif path.endswith('/model') and method == 'PATCH':
            value = route.request.post_data_json['model_config_id']
            chats[key]['model_config_id'] = value
            chats[key]['selected_model'] = next(item for item in models if item['id'] == value)
            result = chats[key]
        elif path.endswith('/memory'):
            result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        else:
            result = chats[key]
    else:
        unexpected.append((method, path))
        route.fulfill(status=500, json={'error': {'code': 'UNEXPECTED', 'message': path}})
        return
    route.fulfill(json=result)


# 记录本轮已通过的专家控件检查。
def check(name):
    report['checks'].append(name)


# 展开输入框里的专家菜单，返回后续操作使用的菜单定位器。
def actions(page):
    page.locator('.composer-agent-label').click()
    menu = page.get_by_role('menu', name='专家操作', exact=True)
    expect(menu).to_be_visible()
    return menu


# 从专家菜单进入更换流程并取得选择对话框。
def picker(page):
    actions(page).get_by_role('menuitem', name='更换专家', exact=False).click()
    dialog = page.get_by_role('dialog', name='选择专家', exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role('radio', name='选择专家 聊刊论文', exact=True)).to_be_attached()
    return dialog


# 在选择对话框中定位并点击指定名称的专家。
def choose(dialog, name):
    dialog.get_by_role('radio', name='选择专家 ' + name, exact=True).locator('..').click()


# 向文件输入框提供测试文档以验证草稿附件的保留。
def upload(page):
    page.locator('input[type=file]').set_input_files({'name': '待发送材料.txt', 'mimeType': 'text/plain', 'buffer': b'fixture data'})
    expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')


# 进入指定会话并等待页面加载，供后续专家操作使用。
def ready(page, key):
    page.goto('http://127.0.0.1:15173/chat/' + key)
    page.wait_for_load_state('networkidle')
    expect(page.locator('.composer-agent-label')).to_be_enabled()


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    page.route('**/api/v1/**', handle)
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        ready(page, 'paper')
        page.get_by_role('textbox', name='输入内容', exact=True).fill('请保留这份论文写作草稿')
        menu = actions(page)
        expect(menu.get_by_role('menuitem', name='更换专家', exact=False)).to_be_visible()
        expect(menu.get_by_role('menuitem', name='移除专家', exact=False)).to_be_visible()
        page.screenshot(path=str(artifacts / 'desktop-expert-actions.png'), full_page=True)
        menu.get_by_role('menuitem', name='写作设置', exact=False).click()
        expect(page.get_by_role('dialog').get_by_text('补充写作信息', exact=True)).to_be_visible()
        page.keyboard.press('Escape')
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('请保留这份论文写作草稿')
        assert not attempts
        check('expert_badge_exposes_change_settings_remove_and_settings_keep_draft')

        dialog = picker(page)
        expect(dialog.get_by_role('radio', name='选择专家 聊刊论文', exact=True)).to_be_checked()
        dialog.get_by_role('button', name='确认选择', exact=True).click()
        expect(dialog).not_to_be_visible()
        assert not attempts
        check('choosing_current_expert_does_not_create_another_conversation')

        page.locator('.composer-model-select').click()
        page.locator('.n-base-select-option').filter(has_text='模型2').click()
        upload(page)
        state['fail'] = True
        page.get_by_role('button', name='移除当前专家', exact=True).click()
        expect(page.get_by_text('创建暂不可用，请重试', exact=True)).to_be_visible()
        expect(page.get_by_role('button', name='移除当前专家', exact=True)).to_be_enabled()
        expect(page).to_have_url('http://127.0.0.1:15173/chat/paper')
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('请保留这份论文写作草稿')
        check('failed_remove_preserves_original_expert_model_text_and_unsent_attachment')

        page.get_by_role('button', name='移除当前专家', exact=True).click()
        expect(page.locator('.composer-agent-badge')).to_have_count(0)
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('请保留这份论文写作草稿')
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        assert created[-1]['agent_key'] is None and created[-1]['model_config_id'] == 'model-2'
        assert chats['paper']['agent_key'] == 'academic-paper' and project == original_project
        check('remove_returns_to_ask_with_draft_model_attachment_and_preserves_original_project')

        ready(page, 'paper')
        page.get_by_role('textbox', name='输入内容', exact=True).fill('带给综述专家的草稿')
        upload(page)
        dialog = picker(page)
        choose(dialog, '综述专家')
        with page.expect_response(lambda response: response.url.endswith('/auth/me')):
            page.evaluate('window.dispatchEvent(new Event("focus"))')
        page.wait_for_load_state('networkidle')
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role('radio', name='选择专家 综述专家', exact=True)).to_be_checked()
        check('unchanged_authorization_refresh_preserves_expert_picker_selection')
        dialog.get_by_role('button', name='确认选择', exact=True).click()
        expect(page.locator('.composer-agent-label')).to_contain_text('综述专家')
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('带给综述专家的草稿')
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        assert created[-1]['agent_key'] == 'academic-review' and created[-1]['model_config_id'] == 'model-2'
        check('academic_expert_change_moves_only_unsent_input_and_keeps_old_project')

        dialog = picker(page)
        choose(dialog, '文稿生成')
        dialog.get_by_role('button', name='确认选择', exact=True).click()
        expect(page.locator('.agent-chat')).to_be_visible()
        expect(page.locator('.composer-agent-label')).to_contain_text('文稿生成')
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('带给综述专家的草稿')
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        actions(page).get_by_role('menuitem', name='移除专家', exact=False).click()
        expect(page.locator('.composer-agent-badge')).to_have_count(0)
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        check('manuscript_handoff_and_menu_remove_share_the_same_safe_input_transfer')

        page.get_by_role('button', name='添加资料', exact=True).click()
        page.get_by_role('menuitem', name='选择专家', exact=True).click()
        page.get_by_role('option', name='召唤综述专家', exact=True).click()
        expect(page.locator('.composer-agent-label')).to_contain_text('综述专家')
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('带给综述专家的草稿')
        check('ordinary_chat_can_select_an_expert_without_losing_pending_attachments')

        ready(page, 'review')
        page.locator('.academic-chat-template-card').first.click()
        page.get_by_role('button', name='原文资料', exact=True).click()
        material = page.get_by_role('dialog')
        material.get_by_role('textbox', name='资料题名', exact=True).fill('未提交原文')
        material.get_by_role('textbox', name='资料原文', exact=True).fill('这里是需要保留的原文资料。')
        material.get_by_role('button', name='加入待发送资料', exact=True).click()
        expect(page.get_by_role('button', name='移除当前专家', exact=True)).to_be_disabled()
        menu = actions(page)
        expect(menu.get_by_role('menuitem', name='更换专家', exact=False)).to_be_disabled()
        expect(menu.get_by_role('menuitem', name='移除专家', exact=False)).to_be_disabled()
        expect(menu).to_contain_text('请先发送或移除待发送原文资料')
        page.keyboard.press('Escape')
        page.get_by_role('button', name='移除待提交原文', exact=True).click()
        expect(page.get_by_role('button', name='移除当前专家', exact=True)).to_be_enabled()
        check('pending_pasted_material_is_explained_and_never_silently_discarded')

        ready(page, 'paper')
        page.get_by_role('textbox', name='输入内容', exact=True).fill('旧请求中的草稿')
        state['hold'] = True
        page.get_by_role('button', name='移除当前专家', exact=True).click()
        expect(page.get_by_role('button', name='移除当前专家', exact=True)).to_be_disabled()
        page.locator('.desktop-sidebar a[href="/chat/plain"]').evaluate('(link) => link.click()')
        expect(page).to_have_url('http://127.0.0.1:15173/chat/plain')
        page.locator('.desktop-sidebar a[href="/chat/paper"]').evaluate('(link) => link.click()')
        expect(page.locator('.composer-agent-label')).to_be_enabled()
        page.get_by_role('textbox', name='输入内容', exact=True).fill('返回后写下的新草稿')
        route, result = held.pop()
        route.fulfill(json=result)
        state['hold'] = False
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('返回后写下的新草稿')
        expect(page).to_have_url('http://127.0.0.1:15173/chat/paper')
        check('a_b_a_navigation_rejects_late_create_response_and_preserves_new_input')

        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            menu = actions(page)
            box = menu.bounding_box()
            assert box and box['x'] >= 0 and box['x'] + box['width'] <= width + 1
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(artifacts / f'mobile-actions-{width}.png'), full_page=True)
            page.keyboard.press('End')
            expect(menu.get_by_role('menuitem', name='移除专家', exact=False)).to_be_focused()
            page.keyboard.press('Escape')
            expect(menu).not_to_be_visible()
            expect(page.locator('.composer-agent-label')).to_be_focused()
        check('mobile_actions_fit_390_320_and_keyboard_navigation_returns_focus')

        page.set_viewport_size({'width': 1440, 'height': 1000})
        page.goto('http://127.0.0.1:15173/chat/active')
        page.wait_for_load_state('networkidle')
        expect(page.locator('.composer-agent-label')).to_be_disabled()
        expect(page.get_by_role('button', name='移除当前专家', exact=True)).to_be_disabled()
        check('active_run_disables_expert_change_and_remove_without_cancelling_the_run')
        assert project == original_project and chats['paper']['agent_key'] == 'academic-paper'
        assert not run_calls and not unexpected and not errors, (run_calls, unexpected, errors)
        check('no_automatic_generation_unexpected_api_or_javascript_errors')
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        page.screenshot(path=str(artifacts / 'failure.png'), full_page=True)
        raise
    finally:
        report['errors'] = errors
        report['unexpected'] = unexpected
        report['created_conversations'] = len(created)
        (artifacts / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
        print(json.dumps(report, ensure_ascii=True))
