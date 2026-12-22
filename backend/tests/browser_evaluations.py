"""用本地模拟 Ollama 服务驱动真实评测队列，在浏览器验证题库和评测运行流程。"""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment
from tests.test_workbuddy_runtime import import_archive

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / 'artifacts'
report = {'mode': 'real_ui_api_worker_local_model_transport', 'checks': [], 'result': 'running'}
OUTPUT = 'Major：存在数据泄漏，建议按时间顺序划分，仅用训练集统计归一化。补充基线对照、重复实验和置信区间。Minor：明确适用范围并补充图表说明。'


class ModelServer(BaseHTTPRequestHandler):
    # 屏蔽本地评测模型服务的默认访问日志。
    def log_message(self, *args):
        pass

    # 读取评测请求中的模型消息，向调用方返回当前场景的模拟结果。
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        messages = body['messages']
        if '独立交付检查员' in messages[0]['content']:
            answer = {'passed': True, 'findings': ['审稿意见对应材料'], 'next_action': '交付'}
        else:
            payload = json.loads(messages[1]['content'])
            if not any(o['name'] == 'read_file' for o in payload['observations']):
                answer = dict(action='tool', summary='读取论文', name='read_file', arguments={'file_id': payload['request']['attachments'][0]['id']})
            elif not payload['reviewed']:
                answer = dict(action='reflect', summary='核对审稿意见', arguments={'candidate': OUTPUT})
            else:
                answer = dict(action='update_tasks', summary='完成审稿', changes=[{'task_id': t['id'], 'status': 'completed'} for t in payload['tasks']])
        data = (json.dumps({'message': {'content': json.dumps(answer, ensure_ascii=False)}, 'done': False}) + '\n' +
            json.dumps({'message': {'content': ''}, 'done': True, 'prompt_eval_count': 1000, 'eval_count': 100}) + '\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/x-ndjson')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


# 创建独立浏览器上下文并使用指定账号登录，隔离各角色的会话。
def login(browser, account, password):
    context = browser.new_context(viewport={'width': 1440, 'height': 1080}, reduced_motion='reduce')
    page = context.new_page()
    page.set_default_timeout(20000)
    # 为登录请求补入目标账号所属的组织。
    def org(route):
        body = route.request.post_data_json
        body['org_slug'] = account.org_slug
        route.continue_(post_data=json.dumps(body))
    page.route('**/api/v1/auth/login', org)
    page.goto('http://127.0.0.1:15173/login')
    page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
    page.get_by_role('textbox', name='密码', exact=True).fill(password)
    page.get_by_role('button', name='登录', exact=True).click()
    expect(page.locator('.app-shell')).to_be_visible()
    return context, page


# 准备评测环境并通过浏览器执行和核对评测流程。
def main():
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
    password = 'Evaluation-browser-' + uuid4().hex
    fixture = environment.__wrapped__(engine, password, hash_password(password))
    server = ThreadingHTTPServer(('127.0.0.1', 18999), ModelServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = next(fixture)
    try:
        admin = env.client('one_admin')
        model = admin.post('/api/v1/model-configs', json={'name': '评测浏览器验证模型', 'provider': 'ollama',
            'model_type': 'chat', 'base_url': 'http://127.0.0.1:18999', 'model_name': 'bounded-test',
            'max_tokens': 4096, 'context_window_tokens': 131072, 'is_default': True})
        assert model.status_code == 201, model.text
        imported = import_archive(admin, (ROOT / 'artifacts/workbuddy-paper-reviewer/paper-review-1.0.0.zip').read_bytes(), 'paper-review')
        assert imported['agents']
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context, page = login(browser, env.accounts['one_admin'], password)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto('http://127.0.0.1:15173/admin/evaluations')
            expect(page.get_by_role('heading', name='专家评测', exact=True)).to_be_visible()
            expect(page.get_by_text('评测进程在线', exact=True)).to_be_visible()
            page.get_by_role('button', name='用例与题库', exact=True).click()
            page.get_by_role('button', name='准备论文审稿验证集', exact=True).click()
            modal = page.get_by_role('dialog')
            expect(modal).to_be_visible()
            public_draft = json.loads(modal.locator('textarea').input_value())
            assert len(public_draft['cases']) == 18
            assert modal.locator('.n-checkbox--checked').count() == 6
            assert all(c['provenance']['material_kind'] == 'versioned_arxiv_excerpt' for c in public_draft['cases'])
            assert public_draft['name'] == 'AI/RAG公开审稿评测集 v1.0'
            page.screenshot(path=str(ARTIFACTS / 'rag-public-review-dataset-desktop.png'), full_page=True)
            page.get_by_role('button', name='发布选中用例的固定版本', exact=True).click()
            expect(modal).to_be_hidden()
            published = admin.get('/api/v1/evaluations/datasets').json()['items'][0]
            assert published['case_count'] == 6
            public_cases = admin.get('/api/v1/evaluations/datasets/' + published['id']).json()['cases']
            assert all(c['provenance']['split'] == 'validation' for c in public_cases)
            assert published['name'].endswith('验证集')
            report['checks'].append('publish_public_rag_validation_split_with_version_and_mirror_metadata')
            page.get_by_role('button', name='准备论文审稿验证集', exact=True).click()
            expect(modal).to_be_visible()
            modal.locator('.n-select').first.click()
            page.get_by_text('海工公开审稿评测集（真实原稿与公开审稿）', exact=True).click()
            expect(modal.locator('textarea')).to_have_value(re.compile(r'"name": "海工公开审稿评测集'))
            expect(modal.locator('.n-checkbox--checked')).to_have_count(6)
            assert json.loads(modal.locator('textarea').input_value())['name'] == '海工公开审稿评测集 v1.0'
            page.get_by_role('button', name='发布选中用例的固定版本', exact=True).click()
            expect(modal).to_be_hidden()
            published_marine = admin.get('/api/v1/evaluations/datasets').json()['items'][0]
            assert published_marine['case_count'] == 6 and '海工' in published_marine['name']
            report['checks'].append('publish_public_marine_validation_split_with_source_metadata')
            page.get_by_role('button', name='准备论文审稿验证集', exact=True).click()
            expect(modal).to_be_visible()
            draft = admin.get('/api/v1/evaluations/starter').json()
            draft['cases'] = draft['cases'][:1]
            modal.locator('textarea').fill(json.dumps(draft, ensure_ascii=False))
            page.get_by_role('button', name='从JSON更新用例清单', exact=True).click()
            page.get_by_role('button', name='发布选中用例的固定版本', exact=True).click()
            expect(modal).to_be_hidden()
            report['checks'].append('publish_versioned_synthetic_paper_dataset')
            page.get_by_role('button', name='新建评测', exact=True).click()
            page.get_by_role('button', name='冻结配置并创建评测', exact=True).click()
            page.wait_for_url('**/admin/evaluations/runs/*')
            expect(page.get_by_text('待质量复核', exact=True)).to_be_visible(timeout=60000)
            page.get_by_role('button', name='查看证据', exact=True).click()
            expect(page.locator('.eval-output')).to_contain_text('数据泄漏')
            page.locator('textarea').fill('逐条核对原文，意见正确且修改建议可执行，已确认未伪造实验。')
            page.get_by_role('button', name='保存质量复核', exact=True).click()
            expect(page.get_by_role('button', name='批准为基线', exact=True)).to_be_visible()
            # 证据与复核现位于抽屉内；等待提交结束后返回批次页面操作。
            review_drawer = page.locator('.n-drawer')
            expect(review_drawer.locator('form')).not_to_have_attribute('inert', '')
            review_drawer.get_by_role('button', name='close', exact=True).click()
            expect(review_drawer).to_be_hidden()
            page.get_by_role('button', name='批准为基线', exact=True).click()
            expect(page.get_by_text('已批准基线', exact=True)).to_be_visible(timeout=20000)
            report['checks'].append('real_worker_grades_human_review_baseline')
            page.screenshot(path=str(ARTIFACTS / 'evaluation-desktop.png'), full_page=True)
            page.reload()
            expect(page.get_by_text('已批准基线', exact=True)).to_be_visible()
            expect(page.get_by_role('navigation', name='管理分类').get_by_role('link', name='专家评测')).to_have_attribute('aria-current', 'page')
            report['checks'].append('reload_recovers_persistent_result_and_navigation')
            with page.expect_download() as download:
                page.get_by_role('button', name='导出JSON报告', exact=True).click()
            payload = json.loads(Path(download.value.path()).read_text(encoding='utf-8'))
            assert payload['verdict'] == 'pass' and payload['trials'][0]['events']
            report['checks'].append('download_report_contains_real_evidence')
            page.set_viewport_size({'width': 390, 'height': 844})
            page.wait_for_timeout(300)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
            page.screenshot(path=str(ARTIFACTS / 'evaluation-mobile.png'), full_page=True)
            report['checks'].append('390px_mobile_no_horizontal_page_overflow')
            assert not errors, errors
            assert page.locator('.inline-error').count() == 0
            context.close()
            member_context, member_page = login(browser, env.accounts['one_member'], password)
            member_page.goto('http://127.0.0.1:15173/admin/evaluations')
            expect(member_page).to_have_url('http://127.0.0.1:15173/')
            report['checks'].append('ordinary_member_cannot_open_evaluations')
            member_context.close()
            browser.close()
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        raise
    finally:
        server.shutdown()
        server.server_close()
        next(fixture, None)
        engine.dispose()
        (ARTIFACTS / 'evaluation-browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
