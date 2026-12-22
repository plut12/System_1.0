"""模拟失败运行的 API 响应，验证 Vue 页面提供的恢复操作及按钮状态。

测试使用隔离的受控接口，不调用模型，也不投递后台作业。
"""
import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

out = Path(__file__).resolve().parents[2] / 'artifacts/agent-response-fix'
out.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'checks': [], 'mode': 'real_vue_controlled_api_no_inference'}
now = '2026-10-27T08:00:00Z'
models = [{'id': 'model-1', 'name': '当前模型一', 'model_name': 'fixture', 'provider': 'api', 'is_default': True, 'is_available': True},
          {'id': 'model-2', 'name': '当前模型二', 'model_name': 'fixture', 'provider': 'api', 'is_default': False, 'is_available': True}]
original_text = '完成RAG近3年文献综述撰写'
agents = [{'id': key, 'key': key, 'name': name, 'executor_key': executor, 'category': '写作', 'subtitle': '写作专家',
           'description': '使用已保存资料', 'tags': [], 'examples': [], 'version': 1, 'icon': 'file'}
          for key, name, executor in [('academic-review', '文献综述', 'academic_review'), ('manuscript', '文稿生成', 'manuscript')]]
convs = {key: {'id': key, 'title': title, 'agent_key': agent, 'model_config_id': 'model-1', 'selected_model': models[0],
              'created_at': now, 'updated_at': now, 'chat_mode': 'ask'} for key, title, agent in [
                  ('paper', '失败的文献综述', 'academic-review'), ('manuscript', '失败的文稿', 'manuscript')]}
template = {'id': 'review', 'version_id': 'review-v1', 'key': 'review', 'name': '指定文献主题综述', 'task': 'review',
            'version': 1, 'description': '基于原始资料', 'fields': [], 'sections': [], 'requires_sources': True,
            'target_length': 6000, 'available': True, 'format': 'word', 'language': 'zh'}
project = {'id': 'project', 'conversation_id': 'paper', 'title': '原综述项目', 'template_version_id': 'review-v1',
           'template': template, 'fields': {}, 'target_length': 6000, 'state': 'failed', 'revision': 3,
           'document_revision': 0, 'outline_revision': 0, 'outline_confirmed': False, 'outline': {},
           'sources': [{'id': 'source', 'title': '已保存文献', 'included': True}], 'synthesis': {'evidence_ids': []},
           'document': None, 'versions': [], 'exports': [], 'review': {}, 'run': None}
base = {'agent_name': '文献综述', 'agent_id': 'agent', 'status': 'failed', 'stage': 'evidence:source',
        'stage_label': '提取文献证据', 'created_at': now, 'started_at': now, 'finished_at': now,
        'event_sequence': 7, 'model_name': '旧模型', 'model_config_id': 'model-1', 'title': '原任务',
        'error_code': 'MODEL_STREAM_TOTAL_TOO_LARGE', 'error_message': '模型响应累计传输量超过上限，请缩小材料或输出要求',
        'error_diagnostics': {'limit_kind': 'transport_bytes', 'limit': 16777216, 'received_bytes': 16777217,
                              'content_characters': 0, 'reasoning_characters': 9000, 'max_output_tokens': 8192},
        'can_retry': False, 'restart_required': True, 'retry_blocked_code': 'AGENT_MODEL_CHANGED',
        'retry_blocked_reason': '所选模型配置已修改或停用，请新建任务选择当前配置',
        'steps': [{'name': 'materials', 'label': '解析与核对材料', 'status': 'completed', 'details': {}},
                  {'name': 'evidence:source', 'label': '提取文献证据', 'status': 'failed', 'details': {}}],
        'artifacts': [], 'review': [], 'document_markdown': ''}
runs = {key: [{**copy.deepcopy(base), 'run_id': key + '-old', 'conversation_id': key,
               'brief': {'command': 'prepare', 'section_id': None} if key == 'paper' else {
                   'title': '原文稿标题', 'requirements': '原文稿要求', 'kind': 'report', 'audience': '项目组',
                   'tone': 'formal', 'target_length': 1200, 'reference_text': '原已保存参考材料'}}] for key in convs}
old_runs = copy.deepcopy(runs)
project['run'] = runs['paper'][0]
attempts, retried, errors, unexpected = [], [], [], []
state = {'fail_next': True}


# 按请求路径和方法返回专家运行及恢复场景所需的接口响应。
def handle(route):
    parts = urlsplit(route.request.url)
    path, method = parts.path.removeprefix('/api/v1'), route.request.method
    query = parse_qs(parts.query)
    if path == '/auth/refresh':
        result = {'access_token': 'recovery-fixture'}
    elif path == '/auth/me':
        result = {'id': 'user', 'membership_id': 'member', 'username': 'tester', 'display_name': '项目成员',
                  'org': {'id': 'org', 'name': '海工项目组'}, 'is_system_admin': False,
                  'permissions': ['chat:use', 'agents:use', 'skills:use', 'files:read', 'files:write']}
    elif path == '/conversations':
        result = {'items': list(convs.values()), 'total': 2, 'page': 1, 'page_size': 30}
    elif path == '/conversations/activity':
        result = {'items': []}
    elif path == '/conversations/options':
        result = {'models': models, 'skills': [], 'knowledge': {'available': False, 'items': []}}
    elif path.startswith('/conversations/'):
        key = path.split('/')[2]
        if path.endswith('/messages'):
            result = {'items': [{'id': key + '-question', 'role': 'user', 'content': original_text, 'created_at': '2026-10-27T07:59:59Z', 'attachments': [], 'status': 'complete'},
                {'id': key + '-old', 'role': 'assistant', 'content': '', 'created_at': now, 'attachments': [], 'status': 'failed',
                 'reply_to_id': key + '-question', 'run': {'agent_run_id': key + '-old'}}], 'total': 2, 'page': 1, 'page_size': 50}
        elif path.endswith('/model'):
            convs[key]['model_config_id'] = route.request.post_data_json['model_config_id']
            result = convs[key]
        else:
            result = convs[key]
    elif path == '/agents/manuscript/options':
        agent = next(item for item in agents if item['key'] == query['agent_key'][0])
        result = {'agent_key': agent['key'], 'agent_name': agent['name'], 'executor_key': agent['executor_key'],
                  'agent_enabled': True, 'agent_version_id': 'version', 'version': 1, 'models': models,
                  'worker_online': True, 'export_ready': True, 'can_create': True, 'kinds': []}
    elif path == '/agents/catalog':
        result = {'items': agents}
    elif path == '/academic/templates':
        result = {'items': [template]}
    elif path == '/academic/conversations/paper':
        result = {'project': project}
    elif path.endswith('/preflight'):
        result = {'ready': True, 'issues': [], 'warnings': []}
    elif path in ('/academic/projects/project/runs', '/agents/manuscript/runs') and method == 'POST':
        data = route.request.post_data_json
        key = 'paper' if path.startswith('/academic/') else 'manuscript'
        attempts.append((key, copy.deepcopy(data)))
        if state['fail_next']:
            state['fail_next'] = False
            return route.fulfill(status=503, json={'error': {'code': 'CREATE_TEMPORARY', 'message': '新执行暂未创建，请重试'}})
        result = {**copy.deepcopy(base), 'run_id': key + '-new', 'conversation_id': key, 'status': 'queued', 'stage': 'queued',
                  'error_code': None, 'error_message': None, 'can_retry': False, 'restart_required': False,
                  'error_diagnostics': {}, 'steps': [], 'brief': runs[key][0]['brief']}
        runs[key].append(result)
        if key == 'paper':
            project['run'] = result
    elif path == '/agents/runs':
        rows = runs[query['conversation_id'][0]]
        result = {'items': list(reversed(rows)), 'total': len(rows), 'page': 1, 'page_size': 10}
    elif path.startswith('/agents/runs/'):
        key = path.split('/')[3]
        result = next(item for group in runs.values() for item in group if item['run_id'] == key)
        if path.endswith('/events'):
            return route.fulfill(body='', content_type='text/event-stream')
        if path.endswith('/retry'):
            retried.append(key)
    elif path == '/files/chat-attachments' and method == 'POST':
        result = {'id': 'unsent-file', 'name': '草稿附件.txt', 'status': 'ready', 'size_bytes': 6}
    else:
        unexpected.append((method, path))
        return route.fulfill(status=500, json={})
    route.fulfill(json=result)


# 将已通过的浏览器检查写入本轮验收报告。
def check(name):
    report['checks'].append(name)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    page.route('**/api/v1/**', handle)
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto('http://127.0.0.1:15173/chat/paper')
        expect(page.get_by_role('button', name='按当前配置新建执行', exact=True)).to_be_enabled()
        expect(page.get_by_role('button', name='继续未完成步骤', exact=True)).to_have_count(0)
        expect(page.get_by_text('模型响应累计传输量超过上限，请缩小材料或输出要求', exact=True)).to_be_visible()
        page.get_by_text('响应限制诊断', exact=True).click()
        expect(page.locator('.agent-response-diagnostics')).to_contain_text('16,777,217')
        page.screenshot(path=str(out / 'academic-limit-diagnostics.png'), full_page=True)
        assert not attempts and not retried
        check('explicit_limit_and_safe_counters_replace_generic_error_and_block_stale_retry')

        page.get_by_role('textbox', name='输入内容', exact=True).fill('未发送的草稿必须保留')
        page.locator('input[type=file]').set_input_files({'name': '草稿附件.txt', 'mimeType': 'text/plain', 'buffer': b'draft'})
        expect(page.locator('.draft-attachment')).to_contain_text('草稿附件.txt')
        page.get_by_role('button', name='按当前配置新建执行', exact=True).click()
        dialog = page.get_by_role('dialog', name='按当前配置新建执行', exact=True)
        expect(dialog).to_contain_text(original_text)
        expect(dialog).to_contain_text('当前模型一')
        page.screenshot(path=str(out / 'restart-confirmation.png'), full_page=True)
        dialog.get_by_role('button', name='取消', exact=True).click()
        assert not attempts
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('未发送的草稿必须保留')
        check('review_dialog_cancel_keeps_unsent_input_and_makes_no_generation_request')

        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            page.get_by_role('button', name='按当前配置新建执行', exact=True).click()
            box = dialog.bounding_box()
            assert box and box['x'] >= 0 and box['x'] + box['width'] <= width + 1
            assert box['y'] >= 0 and box['y'] + box['height'] <= 844
            page.screenshot(path=str(out / f'restart-mobile-{width}.png'), full_page=True)
            page.keyboard.press('Escape')
            expect(dialog).not_to_be_visible()
        check('mobile_390_320_confirmation_fits_and_escape_never_submits')
        page.set_viewport_size({'width': 1440, 'height': 1000})
        page.locator('.composer-model-select').click()
        page.locator('.n-base-select-option').filter(has_text='当前模型二').click()
        page.get_by_role('button', name='按当前配置新建执行', exact=True).click()
        dialog.get_by_role('button', name='确认新建执行', exact=True).click()
        expect(page.get_by_text('新执行暂未创建，请重试', exact=True).first).to_be_visible()
        expect(page.get_by_role('button', name='按当前配置新建执行', exact=True)).to_be_enabled()
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('未发送的草稿必须保留')
        assert len(runs['paper']) == 1
        check('failed_creation_keeps_original_run_sources_draft_and_attachment')
        page.get_by_role('button', name='按当前配置新建执行', exact=True).click()
        dialog.get_by_role('button', name='确认新建执行', exact=True).click()
        expect(page.get_by_role('button', name='移除当前专家', exact=True)).to_be_disabled()
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('未发送的草稿必须保留')
        expect(page.locator('.draft-attachment')).to_contain_text('草稿附件.txt')
        assert attempts[-1][1]['client_request_id'] == attempts[-2][1]['client_request_id']
        assert attempts[-1][1]['model_config_id'] == 'model-2' and attempts[-1][1]['message'] == original_text
        assert attempts[-1][1]['command'] == 'prepare' and project['sources'][0]['id'] == 'source'
        assert runs['paper'][0] == old_runs['paper'][0] and len(runs['paper']) == 2
        check('academic_new_execution_uses_current_model_original_request_and_idempotency_preserving_history')

        runs['paper'][-1]['status'] = 'completed'
        page.goto('http://127.0.0.1:15173/chat/manuscript')
        expect(page.get_by_role('button', name='按当前配置新建执行', exact=True)).to_be_enabled()
        page.get_by_role('textbox', name='输入内容', exact=True).fill('文稿的新草稿先不要提交')
        state['fail_next'] = True
        page.get_by_role('button', name='按当前配置新建执行', exact=True).click()
        dialog.get_by_role('button', name='确认新建执行', exact=True).click()
        expect(page.get_by_text('新执行暂未创建，请重试', exact=False).first).to_be_visible()
        expect(page.get_by_role('button', name='按当前配置新建执行', exact=True)).to_be_enabled()
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('文稿的新草稿先不要提交')
        assert len(runs['manuscript']) == 1
        check('manuscript_failed_creation_preserves_old_run_and_unsent_input')
        page.get_by_role('button', name='按当前配置新建执行', exact=True).click()
        dialog.get_by_role('button', name='确认新建执行', exact=True).click()
        expect(page.get_by_role('button', name='移除当前专家', exact=True)).to_be_disabled()
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('文稿的新草稿先不要提交')
        assert attempts[-1][0] == 'manuscript' and attempts[-1][1]['requirements'] == '原文稿要求'
        assert attempts[-1][1]['reference_text'] == '原已保存参考材料'
        assert attempts[-1][1]['client_request_id'] == attempts[-2][1]['client_request_id']
        assert len(runs['manuscript']) == 2 and runs['manuscript'][0] == old_runs['manuscript'][0]
        check('manuscript_new_execution_keeps_original_requirements_reference_and_unsent_draft')
        assert not errors and not unexpected and not retried, (errors, unexpected, retried)
        check('no_stale_retry_automatic_submission_unexpected_api_or_javascript_errors')
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        page.screenshot(path=str(out / 'browser-failure.png'), full_page=True)
        raise
    finally:
        report.update(errors=errors, unexpected=unexpected, create_attempts=len(attempts))
        (out / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
        print(json.dumps(report, ensure_ascii=True))
