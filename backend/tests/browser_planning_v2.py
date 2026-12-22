"""通过浏览器验证新旧规划运行的恢复、工具记录、产物展示和移动端布局。"""
import json
import os
import pytest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tasks import TaskAction, TaskJob, TaskRun
from app.modules.agents import loop_model
from app.services import task_runs as runs
from tests.test_autonomous_tasks import create, get, isolated_worker, reply, setup, work
from tests.test_chat_runs import mocked

ARTIFACTS = Path(os.environ['PLANNING_BROWSER_ARTIFACTS']) if os.getenv('PLANNING_BROWSER_ARTIFACTS') else Path(__file__).resolve().parents[2] / 'artifacts' / 'planning-search-loop' / 'browser'
BASE = 'http://127.0.0.1:15173'


# 验证旧规划记录能恢复执行，并在桌面和移动端查看工具及产物。
@pytest.mark.parametrize('recovery', ['compact', 'synthesize'])
def test_browser_legacy_compact_resume_tools_artifacts_and_mobile(environment, owner_engine, password, monkeypatch, recovery):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    code = 'TASK_STEP_LIMIT' if recovery == 'synthesize' else 'TASK_CONTEXT_TOO_LARGE'
    retry_label = '基于已检索资料继续写作' if recovery == 'synthesize' else '整理已有资料后重试'
    _, member, _, conversation = setup(environment, 'api')
    isolated_worker(monkeypatch, environment)
    created = create(member, conversation, '浏览器隔离验收：恢复已保存资料，分节保存并导出可下载文件')
    tasks = [{'id': 'deliver', 'title': '依据已保存资料完成文稿与独立审查',
        'acceptance': '真实保存Markdown、导出PDF并通过独立检查，不重复联网', 'status': 'running'}]
    with Session(owner_engine) as db, db.begin():
        run = db.get(TaskRun, UUID(created['id']))
        run.status, run.stage, run.rounds, run.last_error_code = 'failed', 'failed', 32 if recovery == 'synthesize' else 6, code
        run.finished_at = datetime.now(UTC)
        run.permission_snapshot = {}  # 此夹具模拟引入权限策略前保存的旧检查点。
        run.state = {'tasks': tasks, 'plan_version': 1, 'approved_version': 1,
            'observations': [], 'grants': [], 'reviewed': False, 'artifacts': []}
        if recovery == 'synthesize':
            run.state = {**run.state, 'protocol_version': 2, '_source_keys': [f'https://example.invalid/fixture/{index}' for index in range(8)]}
        db.scalar(select(TaskJob).where(TaskJob.run_id == run.id)).status = 'failed'
        source = TaskAction(org_id=run.org_id, owner_id=run.owner_id, run_id=run.id, position=3,
            kind='tool', name='web_search', status='completed', arguments={'source': 'crossref'},
            result={'source': 'crossref', 'items': [
                {'title': f'隔离夹具模拟来源{index}', 'url': f'https://example.invalid/fixture/{index}', 'summary': '预先保存的测试数据'} for index in range(8)]})
        db.add(source)
        runs.sync_message(db, run)
    decisions, reviews = [], []
    # 读取模型请求中的规划上下文，返回当前恢复场景使用的动作。
    def provider(request):
        body = json.loads(request.content)
        payload = json.loads(body['messages'][1]['content'])
        instruction = body['messages'][0]['content']
        if loop_model.POLICY in instruction or loop_model.LEAN_COORDINATOR_POLICY in instruction:
            decisions.append(payload)
            step = len(decisions)
            if step == 1:
                assert payload['evidence_count'] == 8 and payload['approved']
                if recovery == 'synthesize':
                    assert payload['runtime']['research']['closed']
                    assert payload['execution_budget'] == {'used': 32, 'limit': 64}
                    assert 'web_search' not in {tool['name'] for tool in payload['available_tools']}
                return reply({'action': 'tool', 'summary': '利用已保存资料写作', 'name': 'write_document_section',
                    'arguments': {'title': '恢复章节', 'instructions': '只写隔离测试材料，不伪造真实学术结论', 'target_characters': 500}})
            if step == 2:
                return reply({'action': 'tool', 'summary': '合并已保存章节', 'name': 'assemble_document',
                    'arguments': {'title': '浏览器恢复文稿', 'section_action_ids': [payload['document_parts'][0]['action_id']]}})
            if step == 3:
                return reply({'action': 'tool', 'summary': '导出已保存Markdown', 'name': 'export_document',
                    'arguments': {'file_id': payload['working_draft']['file']['id'], 'format': 'pdf'}})
            if step == 4:
                return reply({'action': 'update_tasks', 'summary': '文稿与导出已经完成',
                    'changes': [{'task_id': 'deliver', 'status': 'completed'}]})
            assert step == 5
            return reply({'action': 'reflect', 'summary': '检查完整保存文件',
                'arguments': {'candidate_file_id': payload['working_draft']['file']['id']}})
        if '章节撰写员' in instruction:
            return reply('## 可恢复的真实文件\n\n' + '这是隔离测试生成的完整章节，不代表学术事实。' * 24 + '\n浏览器尾部验收。')
        assert '独立交付检查员' in instruction
        reviews.append(payload['part']['content'])
        return reply({'passed': True, 'findings': [], 'next_action': '交付'})
    mocked(monkeypatch, provider)
    errors, checks = [], []
    with ThreadPoolExecutor(max_workers=1) as worker, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce', accept_downloads=True)
        page = context.new_page()
        page.set_default_timeout(20000)
        page.on('pageerror', lambda error: errors.append(str(error)))
        account = environment.accounts['one_member']
        # 将规划验收的登录限定到当前组织。
        def login_scope(route):
            payload = route.request.post_data_json
            payload['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(payload))
        page.route('**/api/v1/auth/login', login_scope)
        try:
            page.goto(BASE)
            page.wait_for_load_state('networkidle', timeout=30000)
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.app-shell')).to_be_visible()
            page.goto(BASE + '/chat/' + conversation)
            card = page.locator('.task-run')
            expect(card.get_by_text(code, exact=True)).to_be_visible()
            expect(card.get_by_role('button', name=retry_label, exact=True)).to_be_visible()
            checks.append('legacy_failure_has_specific_reason_and_compact_recovery')
            page.set_viewport_size({'width': 320, 'height': 850})
            card.locator('.task-failure').scroll_into_view_if_needed()
            page.screenshot(path=str(ARTIFACTS / 'planning-failure-320.png'))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.set_viewport_size({'width': 1440, 'height': 1000})
            with page.expect_response(lambda response: response.url.endswith('/retry') and response.request.method == 'POST'):
                card.get_by_role('button', name=retry_label, exact=True).click()
            assert get(member, created['id'])['state']['protocol_version'] == 2
            if recovery == 'synthesize':
                expect(card.get_by_label('检索预算', exact=True)).to_contain_text('已有 8 个不同来源')
            checks.append('explicit_retry_adapts_checkpoint_without_reapproval')
            for expected_tool in ('write_document_section', 'assemble_document', 'export_document'):
                worker.submit(work, owner_engine).result(timeout=90)
                current = get(member, created['id'])
                assert current['status'] == 'waiting_tool' and current['state']['pending']['name'] == expected_tool
                permit = card.get_by_role('button', name='本任务允许此工具', exact=True)
                expect(permit).to_be_visible()
                with page.expect_response(lambda response: response.url.endswith('/respond') and response.request.method == 'POST'):
                    permit.click()
            worker.submit(work, owner_engine).result(timeout=90)
            expect(card.locator('.task-status')).to_have_text('已完成')
            expect(card.get_by_role('button', name='预览文档 浏览器恢复文稿.md', exact=True)).to_be_visible()
            checks.append('three_file_tools_require_separate_approval_and_finish')
            with page.expect_download() as downloaded:
                card.get_by_role('button', name='下载文件 浏览器恢复文稿.pdf', exact=True).click()
            pdf = ARTIFACTS / 'browser-planning-export.pdf'
            downloaded.value.save_as(pdf)
            assert pdf.read_bytes().startswith(b'%PDF-')
            checks.append('authenticated_pdf_download_is_real')
            card.get_by_role('button', name='预览文档 浏览器恢复文稿.md', exact=True).click()
            preview = page.locator('.document-preview')
            expect(preview).to_contain_text('浏览器尾部验收。')
            page.screenshot(path=str(ARTIFACTS / 'planning-completed-desktop.png'))
            page.set_viewport_size({'width': 320, 'height': 850})
            page.screenshot(path=str(ARTIFACTS / 'planning-preview-320.png'))
            preview.get_by_role('button', name='关闭文档预览', exact=True).click()
            expect(preview).not_to_be_visible()
            checks.append('authorized_markdown_preview_contains_complete_tail')
            card.locator('.task-footer').scroll_into_view_if_needed()
            page.screenshot(path=str(ARTIFACTS / 'planning-completed-320.png'))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            checks.append('failure_and_completed_cards_fit_320')
            assert len(decisions) == 5 and reviews and '浏览器尾部验收。' in reviews[-1]
            assert not [action for action in get(member, created['id'])['actions'] if action['name'] == 'web_search' and action['position'] != 3]
            checks.append('saved_sources_reused_without_new_network_search')
            assert not errors
        except BaseException:
            page.screenshot(path=str(ARTIFACTS / 'planning-browser-failure.png'), full_page=True)
            raise
        finally:
            (ARTIFACTS / f'browser-report-{recovery}.json').write_text(json.dumps({'checks': checks, 'page_errors': errors}, ensure_ascii=False, indent=2), encoding='utf-8')
            context.close()
            browser.close()
