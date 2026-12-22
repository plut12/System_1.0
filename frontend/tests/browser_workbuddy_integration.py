"""用受控接口在浏览器中验证 WorkBuddy 能力包导入与专家会话的页面交互。

启动所需服务后运行 backend/.venv/Scripts/python.exe frontend/tests/browser_workbuddy_integration.py。
"""
import copy
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / 'artifacts' / 'workbuddy-integration' / 'browser'
ARTIFACTS.mkdir(parents=True, exist_ok=True)
BASE = os.environ.get('WORKBUDDY_TEST_BASE', 'http://127.0.0.1:15173')
NOW = '2026-10-28T03:00:00Z'
MODELS = [{'id': f'model-{i}', 'name': f'模型{i}', 'model_name': f'fixture-{i}', 'provider': 'api',
           'is_default': i == 1, 'is_available': True} for i in (1, 2)]
AGENT = {'id': 'expert-1', 'key': 'wb-paper-guide', 'name': '论文写作专家', 'subtitle': '导入专家',
         'description': '从选题、开题到论文结构，按已有资料逐步指导。', 'category': '学术写作', 'tags': ['论文'],
         'icon': 'file', 'examples': ['给我三个可行选题'], 'version': 1, 'executor_key': 'workbuddy',
         'enabled': True, 'steps': [], 'abilities': []}
CHATS = {key: {'id': key, 'title': title, 'agent_key': expert, 'chat_mode': 'ask', 'skill_id': None,
               'model_config_id': 'model-1', 'selected_model': MODELS[0], 'selected_skill': None,
               'knowledge_base_ids': [], 'created_at': NOW, 'updated_at': NOW}
         for key, title, expert in [('expert', '专家测试会话', AGENT['key']), ('plain', '普通问答', None)]}
MESSAGES = {key: [] for key in CHATS}
RUNS, STARTS, RESPONSES, IMPORTS, PREVIEWS, CREATES, SAVES, ERRORS, UNEXPECTED = {}, [], [], [], [], [], [], [], []
STATE = {'preview': 'normal', 'import_fail': False, 'start_status': 'waiting_input', 'messages_fail_next': False}
LONG_SKILL = {'id': 'long-skill', 'key': 'wb-long-source', 'name': '长来源技能', 'description': '原包完整规程',
              'instructions': '完整来源规程。' * 2000, 'version': 1, 'stage': 'custom', 'is_visible': True,
              'is_enabled': False, 'is_builtin': False, 'created_at': NOW, 'updated_at': NOW,
              'input_schema': {}, 'output_schema': {}, 'tool_names': [], 'required_permissions': []}
REPORT = {'result': 'running', 'mode': 'real_vue_controlled_api', 'checks': []}


# 将已通过的资源页面检查记入报告。
def check(name):
    REPORT['checks'].append(name)


# 构造能力包预检的身份、内容哈希及定义信息，供导入界面使用。
def package_preview():
    value = {'package': {'name': 'thesis-writing-guide', 'version': '1.0.0', 'namespace': 'paper-guide',
                        'sha256': 'a' * 64, 'kind': 'expert', 'file_count': 4, 'archive_bytes': 200,
                        'existing': None, 'conflict': STATE['preview'] == 'conflict'},
             'agents': [{'source_name': 'thesis-writing-guide', 'key': AGENT['key'], 'name': AGENT['name'],
                         'description': AGENT['description'], 'is_entry': True, 'skill_keys': []}],
             'skills': [], 'warnings': ['角色规程已适配为原生专家执行器'], 'blockers': [], 'supported': True}
    if STATE['preview'] == 'blocked':
        value['blockers'] = ['必需连接器尚未适配：fixture-mcp']
        value['supported'] = False
    if STATE['preview'] == 'existing':
        value['package']['existing'] = {'id': 'package-1'}
    return value


# 推进运行修订和事件序号，进入终态后清除待处理动作。
def finish(run, status='completed'):
    run.update(status=status, revision=run['revision'] + 1, event_sequence=run['event_sequence'] + 1)
    run['state'].pop('pending', None)
    if status == 'completed':
        run['state'].update(final='已完成选题评估，建议先明确可获得的数据。', reviewed=True,
                            artifacts=[{'id': 'artifact-1', 'name': '选题评估.md', 'size_bytes': 120, 'status': 'ready'}])
        for item in run['state']['tasks']:
            item['status'] = 'completed'
    for message in MESSAGES[run['conversation_id']]:
        if message.get('run', {}).get('task_run_id') == run['id']:
            message['status'] = {'completed': 'complete', 'cancelled': 'cancelled', 'failed': 'failed'}[status]
            message['content'] = run['state'].get('final', '')
    return run


# 按请求方法及路径返回工作区场景所需的会话、任务或管理数据。
def handle(route):
    parts = urlsplit(route.request.url)
    path, method = parts.path.removeprefix('/api/v1'), route.request.method
    query = parse_qs(parts.query)
    if path == '/auth/refresh':
        result = {'access_token': 'workbuddy-ui-fixture'}
    elif path == '/auth/me':
        result = {'id': 'user', 'membership_id': 'member', 'username': 'fixture', 'display_name': '管理员',
                  'org': {'id': 'org', 'name': '测试项目组'}, 'is_system_admin': True,
                  'permissions': ['chat:use', 'agents:use', 'skills:use', 'files:read', 'files:write',
                                  'agents:manage', 'skills:manage', 'memory:manage_self']}
    elif path == '/workspaces':
        result = {'items': [], 'total': 0, 'page': 1, 'page_size': 5}
    elif path == '/conversations/activity':
        result = {'items': []}
    elif path == '/conversations/options':
        result = {'models': MODELS, 'skills': [], 'knowledge': {'available': False, 'items': []},
                  'max_attachments': 10, 'ask_file_qa': True, 'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/agents/catalog':
        result = {'items': [AGENT]}
    elif method == 'GET' and path in ('/catalog-layouts/agents', '/catalog-layouts/skills', '/catalog-layouts/tools'):
        result = {'version': 0, 'custom': False, 'blocks': []}
    elif path == '/capability-library':
        result = {'items': []}
    elif path == '/agents/executors':
        result = {'items': [{'key': 'workbuddy', 'name': '导入专家', 'required_skills': []},
                            {'key': 'manuscript', 'name': '文稿', 'required_skills': ['planning', 'drafting', 'reviewing']}]}
    elif path in ['/admin/agents', '/admin/skills']:
        rows = [LONG_SKILL] if path.endswith('/skills') else []
        result = {'items': rows, 'total': len(rows), 'page': 1, 'page_size': 20}
    elif path == '/admin/skills/long-skill' and method == 'PATCH':
        body = route.request.post_data_json
        SAVES.append(body)
        LONG_SKILL.update(body)
        LONG_SKILL['version'] += 1
        result = LONG_SKILL
    elif path == '/admin/capability-packages/preview':
        PREVIEWS.append(route.request.post_data_buffer.decode('utf-8', errors='replace'))
        result = package_preview()
    elif path == '/admin/capability-packages' and method == 'POST':
        IMPORTS.append(route.request.post_data_buffer.decode('utf-8', errors='replace'))
        if STATE['import_fail']:
            STATE['import_fail'] = False
            route.fulfill(status=409, json={'error': {'code': 'PACKAGE_CONFLICT', 'message': '命名空间已被其他内容使用，请重试'}})
            return
        result = {'package': {'id': 'package-1', **package_preview()['package']}, 'agents': [], 'skills': [],
                  'warnings': [], 'blockers': package_preview()['blockers'], 'reused': False}
    elif path == '/agents/manuscript/options':
        result = {'agent_key': AGENT['key'], 'agent_name': AGENT['name'], 'executor_key': 'workbuddy',
                  'agent_enabled': True, 'agent_version_id': 'version-1', 'version': 1, 'models': MODELS,
                  'kinds': [], 'worker_online': True, 'export_ready': False, 'can_create': True}
    elif path.startswith('/files/artifact-1/preview'):
        result = {'id': 'artifact-1', 'content': '# 选题评估\n\n优先选择资料可获得的研究问题。'}
    elif path == '/files/chat-attachments' and method == 'POST':
        result = {'id': 'upload-1', 'name': '待发送材料.txt', 'size_bytes': 12, 'status': 'ready'}
    elif path.startswith('/task-runs/'):
        run = RUNS[path.split('/')[2]]
        if path.endswith('/respond'):
            body = route.request.post_data_json
            RESPONSES.append(body)
            run.update(revision=run['revision'] + 1, event_sequence=run['event_sequence'] + 1)
            if body['decision'] == 'answer':
                run.update(status='waiting_tool')
                run['state']['pending'] = {'summary': '将选题评估保存到本人文件空间', 'name': 'save_markdown',
                                           'arguments': {'name': '选题评估.md'}}
            else:
                finish(run)
        elif path.endswith('/cancel'):
            finish(run, 'cancelled')
        elif path.endswith('/retry'):
            finish(run)
        result = run
    elif path == '/conversations':
        if method == 'POST':
            body = route.request.post_data_json
            CREATES.append(body)
            key = f'created-{len(CREATES)}'
            result = {**copy.deepcopy(CHATS['plain']), **body, 'id': key}
            CHATS[key] = result
            MESSAGES[key] = []
        else:
            result = {'items': list(CHATS.values()), 'total': len(CHATS), 'page': 1, 'page_size': 30}
    elif path.startswith('/conversations/'):
        key = path.split('/')[2]
        if path.endswith('/task-runs'):
            body = route.request.post_data_json
            STARTS.append(body)
            run_id = f'task-{len(STARTS)}'
            result = {'id': run_id, 'conversation_id': key, 'status': STATE['start_status'], 'stage': 'execute',
                      'revision': 1, 'rounds': 1, 'event_sequence': 1, 'last_error_code': None,
                      'last_error_message': None, 'round_limit': 30, 'model_name': 'fixture',
                      'can_retry': False, 'retry_mode': None, 'actions': [], 'events': [],
                      'state': {'tasks': [{'id': 'goal', 'title': body['content'], 'acceptance': '回应当前问题', 'status': 'running'}],
                                'plan_version': 1, 'approved_version': 1, 'plan_approval': 'automatic', 'reviewed': False,
                                'artifacts': [], 'pending': {'summary': '先明确学科背景', 'questions': [
                                    {'id': 'discipline', 'text': '所属学科？', 'options': ['海洋工程', '其他'], 'multiple': False}]}}}
            if result['status'] == 'failed':
                result.update(can_retry=True, retry_mode='retry', last_error_message='测试模型暂不可用，可从检查点重试')
            RUNS[run_id] = result
            if len(STARTS) == 1:
                STATE['messages_fail_next'] = True
            MESSAGES[key].extend([{'id': run_id + '-u', 'role': 'user', 'content': body['content'], 'status': 'complete',
                                   'created_at': NOW, 'attachments': []},
                                  {'id': run_id + '-a', 'role': 'assistant', 'content': '', 'status': 'failed' if result['status'] == 'failed' else 'streaming',
                                   'created_at': NOW, 'attachments': [], 'run': {'task_run_id': run_id, 'agent_key': AGENT['key'],
                                   'mode': {'key': 'workbuddy', 'name': AGENT['name'], 'version': 1, 'sha256': 'a' * 64}}}])
        elif path.endswith('/permission-mode'):
            result = {'permission_mode': 'default', 'permission_revision': 0, 'allowed_modes': ['default']}
        elif path.endswith('/messages'):
            if STATE['messages_fail_next']:
                STATE['messages_fail_next'] = False
                route.fulfill(status=503, json={'error': {'code': 'HISTORY_UNAVAILABLE', 'message': '历史记录暂不可用'}})
                return
            result = {'items': MESSAGES[key], 'total': len(MESSAGES[key]), 'page': 1, 'page_size': 50}
        elif path.endswith('/model') and method == 'PATCH':
            CHATS[key]['model_config_id'] = route.request.post_data_json['model_config_id']
            result = CHATS[key]
        elif path.endswith('/memory'):
            result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        else:
            result = CHATS[key]
    else:
        UNEXPECTED.append((method, path))
        route.fulfill(status=500, json={'error': {'code': 'UNEXPECTED', 'message': path}})
        return
    route.fulfill(json=result)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    page.set_default_timeout(60000)
    page.route('**/api/v1/**', handle)
    page.on('pageerror', lambda error: ERRORS.append(str(error)))
    page.on('console', lambda message: REPORT.setdefault('console_errors', []).append(message.text) if message.type == 'error' else None)
    page.on('requestfailed', lambda request: REPORT.setdefault('failed_requests', []).append({'url': request.url, 'failure': request.failure}))
    try:
        page.goto(BASE + '/admin/agents-skills')
        page.wait_for_load_state('networkidle')
        page.get_by_role('button', name='导入实现包', exact=True).click()
        modal = page.get_by_role('dialog')
        modal.locator('input[type=file]').set_input_files({'name': 'paper.zip', 'mimeType': 'application/zip', 'buffer': b'fixture archive'})
        modal.get_by_role('button', name='预览实现包', exact=True).click()
        expect(modal.get_by_label('实现包预览')).to_contain_text('a' * 64)
        expect(modal).to_contain_text('此包没有随包 Skill')
        assert not IMPORTS and not STARTS
        modal.get_by_role('textbox', name='导入命名空间', exact=True).fill('changed')
        expect(modal.get_by_label('实现包预览')).to_have_count(0)
        expect(modal.get_by_role('button', name='导入并启用', exact=True)).to_be_disabled()
        check('preview_shows_hash_and_zero_skill_role_without_import_or_execution_and_namespace_change_invalidates')

        STATE['preview'] = 'conflict'
        modal.get_by_role('button', name='预览实现包', exact=True).click()
        expect(modal).to_contain_text('命名空间已被其他内容使用')
        expect(modal.get_by_role('button', name='导入并启用', exact=True)).to_be_disabled()
        STATE['preview'] = 'blocked'
        modal.get_by_role('button', name='重新预览', exact=True).click()
        expect(modal).to_contain_text('必需连接器尚未适配')
        expect(modal.get_by_role('switch', name='导入后启用', exact=True)).to_be_disabled()
        page.screenshot(path=str(ARTIFACTS / 'import-blocked-desktop.png'), full_page=True)
        STATE['import_fail'] = True
        modal.get_by_role('button', name='导入为停用定义', exact=True).click()
        expect(modal).to_contain_text('命名空间已被其他内容使用，请重试')
        expect(modal.get_by_label('实现包预览')).to_be_visible()
        modal.get_by_role('button', name='导入为停用定义', exact=True).click()
        expect(modal).not_to_be_visible()
        assert 'name="expected_sha256"' in IMPORTS[-1] and 'a' * 64 in IMPORTS[-1]
        assert 'name="enable"\r\n\r\nfalse' in IMPORTS[-1]
        assert not STARTS
        check('conflict_blocks_import_and_unmapped_dependency_can_only_save_disabled_with_hash_and_retry')

        page.goto(BASE + '/admin/agents-skills?tab=skills')
        page.get_by_role('button', name='编辑 长来源技能', exact=True).click()
        editor = page.get_by_role('dialog')
        instructions = editor.get_by_role('textbox', name='定义指令', exact=True)
        expect(instructions).to_have_value(LONG_SKILL['instructions'])
        expect(instructions).to_have_attribute('readonly', '')
        assert instructions.get_attribute('maxlength') is None
        editor.get_by_role('textbox', name='定义名称', exact=True).fill('长来源技能改名')
        editor.get_by_role('button', name='保存定义', exact=True).click()
        expect(editor).not_to_be_visible()
        assert SAVES[-1]['name'] == '长来源技能改名' and 'instructions' not in SAVES[-1]
        check('long_imported_instructions_are_readonly_complete_and_metadata_edit_omits_unchanged_source')

        page.goto(BASE + '/chat/expert')
        expect(page.get_by_label('导入专家会话')).to_be_visible()
        expect(page.locator('.composer-agent-label')).to_contain_text(AGENT['name'])
        assert not STARTS
        expect(page.locator('.ws-trigger')).to_be_visible()
        page.get_by_role('textbox', name='输入内容', exact=True).fill('请帮助我选择毕业论文题目')
        page.get_by_role('button', name='运行专家', exact=True).click()
        expect(page.locator('.ws-trigger')).to_have_count(0)
        expect(page.get_by_label('已提交的专家任务')).to_be_visible()
        expect(page.get_by_role('alert')).to_contain_text('历史记录暂不可用')
        check('first_expert_submission_hides_workspace_even_when_history_is_unavailable')
        expect(page.get_by_role('form', name='补充任务信息')).to_be_visible()
        expect(page.get_by_text('专家工作清单', exact=True)).to_be_visible()
        expect(page.get_by_text('已确认', exact=True)).to_have_count(0)
        expect(page.locator('.composer-agent-label')).to_be_disabled()
        expect(page.get_by_role('button', name='移除当前专家', exact=True)).to_be_disabled()
        page.get_by_role('radio', name='海洋工程', exact=True).check()
        page.get_by_role('button', name='提交补充并继续', exact=True).click()
        expect(page.get_by_role('group', name='工具调用许可')).to_be_visible()
        page.screenshot(path=str(ARTIFACTS / 'expert-tool-permission.png'), full_page=True)
        page.get_by_role('button', name='仅允许这次', exact=True).click()
        expect(page.get_by_role('dialog', name='文档预览')).to_have_count(0)
        expect(page.get_by_label('文档预览', exact=True)).to_be_visible()
        expect(page.get_by_label('文档预览', exact=True)).to_contain_text('优先选择资料可获得的研究问题')
        page.get_by_role('button', name='关闭文档预览', exact=True).click()
        expect(page.locator('.assistant-message .assistant-markdown')).to_contain_text('已完成选题评估')
        assert len(STARTS) == 1 and STARTS[0]['client_request_id']
        assert [item['decision'] for item in RESPONSES] == ['answer', 'allow_once']
        check('successful_create_survives_history_failure_and_generic_task_handles_questions_tool_permission_artifacts_without_false_plan_approval')

        page.reload()
        expect(page.get_by_label('文档预览', exact=True)).to_be_visible()
        page.get_by_role('button', name='关闭文档预览', exact=True).click()
        expect(page.locator('.assistant-message .assistant-markdown')).to_contain_text('已完成选题评估')
        assert len(STARTS) == 1
        STATE['start_status'] = 'running'
        page.get_by_role('textbox', name='输入内容', exact=True).fill('继续整理研究时间线')
        page.get_by_role('button', name='运行专家', exact=True).click()
        expect(page.get_by_role('button', name='停止生成', exact=True)).to_be_visible()
        page.get_by_role('button', name='停止生成', exact=True).click()
        expect(page.get_by_text('已停止，清单及已完成记录保留。', exact=True)).to_be_visible()
        expect(page.locator('.composer-agent-label')).to_be_enabled()
        check('refresh_restores_task_without_resubmit_and_explicit_stop_preserves_history')

        STATE['start_status'] = 'failed'
        page.get_by_role('textbox', name='输入内容', exact=True).fill('重试检查点验证')
        page.get_by_role('button', name='运行专家', exact=True).click()
        expect(page.get_by_text('测试模型暂不可用，可从检查点重试', exact=True)).to_be_visible()
        page.get_by_role('button', name='从检查点重试', exact=True).click()
        expect(page.get_by_label('文档预览', exact=True)).to_be_visible()
        page.get_by_role('button', name='关闭文档预览', exact=True).click()
        expect(page.get_by_role('button', name='从检查点重试', exact=True)).to_have_count(0)
        check('failed_task_retry_reuses_persisted_run_and_restores_completed_artifact')

        page.goto(BASE + '/chat/plain')
        page.get_by_role('textbox', name='输入内容', exact=True).fill('保留草稿和材料')
        page.locator('input[type=file]').set_input_files({'name': '待发送材料.txt', 'mimeType': 'text/plain', 'buffer': b'material'})
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        page.get_by_role('button', name='添加资料', exact=True).click()
        page.get_by_role('menuitem', name='选择专家', exact=True).click()
        page.get_by_role('option', name='召唤论文写作专家', exact=True).click()
        expect(page.get_by_label('导入专家会话')).to_be_visible()
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('保留草稿和材料')
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        expect(page.get_by_text('已添加 1 个附件。', exact=False)).to_be_visible()
        before = len(STARTS)
        STATE['start_status'] = 'running'
        page.get_by_role('button', name='交给该专家分析', exact=True).click()
        expect(page.locator('.draft-attachment')).to_have_count(0)
        assert len(STARTS) == before + 1 and STARTS[-1]['attachment_ids'] == ['upload-1']
        expect(page.get_by_role('button', name='停止生成', exact=True)).to_be_visible()
        page.get_by_role('button', name='停止生成', exact=True).click()
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('')
        expect(page.locator('.composer-agent-label')).to_be_enabled()
        # 在专家输入区直接上传附件，移除附件后仍保留新编辑的草稿。
        page.locator('input[type=file]').set_input_files({'name': '待发送材料.txt', 'mimeType': 'text/plain', 'buffer': b'expert material'})
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        page.get_by_role('textbox', name='输入内容', exact=True).fill('保留草稿和材料')
        page.get_by_role('button', name='移除当前专家', exact=True).click()
        expect(page.locator('.composer-agent-label')).to_have_count(0)
        expect(page.locator('.draft-attachment')).to_contain_text('待发送材料.txt')
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('保留草稿和材料')
        check('handoff_attachment_is_submitted_to_expert_and_direct_upload_remains_available')

        page.goto(BASE + '/chat/expert')
        page.wait_for_load_state('networkidle')
        if page.get_by_role('button', name='关闭文档预览', exact=True).count():
            page.get_by_role('button', name='关闭文档预览', exact=True).click()
        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(ARTIFACTS / f'expert-mobile-{width}.png'), full_page=True)
        page.goto(BASE + '/admin/agents-skills')
        page.get_by_role('button', name='导入实现包', exact=True).click()
        modal = page.get_by_role('dialog')
        modal.locator('input[type=file]').set_input_files({'name': 'paper.zip', 'mimeType': 'application/zip', 'buffer': b'fixture archive'})
        modal.get_by_role('button', name='预览实现包', exact=True).click()
        expect(modal.get_by_label('实现包预览')).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(ARTIFACTS / 'import-mobile-320.png'), full_page=True)
        check('expert_and_import_dialog_fit_desktop_390_and_320_pixel_viewports')
        assert not ERRORS and not UNEXPECTED, (ERRORS, UNEXPECTED)
        REPORT['result'] = 'passed'
    except Exception:
        REPORT['result'] = 'failed'
        REPORT['failure_url'] = page.url
        REPORT['failure_body'] = page.locator('body').inner_text()[:3000]
        page.screenshot(path=str(ARTIFACTS / 'failure.png'), full_page=True)
        raise
    finally:
        REPORT.update(errors=ERRORS, unexpected=UNEXPECTED, imports=len(IMPORTS), starts=len(STARTS), responses=RESPONSES)
        (ARTIFACTS / 'report.json').write_text(json.dumps(REPORT, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
        print(json.dumps(REPORT, ensure_ascii=True))


