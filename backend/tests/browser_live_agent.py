"""用已保存模型的隔离副本运行文稿专家，核对技能、流式进度和 DOCX、PDF 导出。"""
import argparse
import io
import json
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
from docx import Document
from playwright.sync_api import expect, sync_playwright
from pypdf import PdfReader
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.secrets import decrypt_api_key
from app.core.security import hash_password
from app.models.agents import AgentJob, AgentRun
from app.models.entities import ModelConfig
from tests.conftest import environment


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--config-id', type=UUID, required=True)
args = parser.parse_args()
ARTIFACTS = Path(__file__).resolve().parents[2] / 'artifacts'
report = {'mode': 'real_model_real_harness_browser_isolated_org', 'result': 'running', 'checks': []}
engine = create_engine(get_settings().migration_database_url, hide_parameters=True, connect_args={'connect_timeout': 5})
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=20,
                   headers={'Origin': 'http://127.0.0.1:15173'})
fixture = None
try:
    with Session(engine) as db:
        source = db.get(ModelConfig, args.config_id)
        if not source or not source.is_enabled or source.model_type != 'chat':
            raise ValueError('需要已启用的对话模型配置')
        body = {field: getattr(source, field) for field in ('provider', 'model_type', 'model_name', 'base_url', 'temperature', 'context_window_tokens')}
        body.update(name='真实文稿 Harness 验收', max_tokens=source.max_tokens, is_default=True)
        if source.api_key_encrypted:
            body['api_key'] = decrypt_api_key(source.api_key_encrypted, source.org_id, source.id)
        report.update(source_config_id=str(source.id), provider=source.provider, model_name=source.model_name)
    password = 'Live-agent-' + uuid4().hex
    fixture = environment.__wrapped__(engine, password, hash_password(password))
    env = next(fixture); account = env.accounts['one_admin']
    result = api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug})
    result.raise_for_status(); api.headers['Authorization'] = 'Bearer ' + result.json()['access_token']
    response = api.post('/model-configs', json=body); body.pop('api_key', None)
    response.raise_for_status(); model = response.json()
    response = api.post('/conversations', json={'title': '真实文稿验收', 'agent_key': 'manuscript', 'model_config_id': model['id']})
    response.raise_for_status(); conversation = response.json()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1500, 'height': 1100}, reduced_motion='reduce', accept_downloads=True)
        errors = []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 只为当前用例补充测试组织标识，不允许影响真实组织请求。
        def org(route):
            data = route.request.post_data_json; data['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(data))
        page.route('**/api/v1/auth/login', org)
        try:
            page.goto('http://127.0.0.1:15173'); page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.app-shell')).to_be_visible()
            page.goto('http://127.0.0.1:15173/chat/' + conversation['id'])
            expect(page.locator('.agent-chat')).to_be_visible()
            page.locator('.composer-agent-label').click()
            page.get_by_role('menuitem', name='写作设置', exact=False).click()
            page.get_by_role('textbox', name='文稿标题', exact=True).fill('项目汇报发言稿验收')
            page.get_by_role('textbox', name='参考材料', exact=True).fill('已完成需求整理和基础平台搭建。实际进度、预算和验收时间尚未确认。')
            page.get_by_role('button', name='完成', exact=True).click()
            page.get_by_role('textbox', name='输入内容', exact=True).fill('请准备一篇简洁的项目汇报发言稿，约600字，只用参考材料事实，缺少数据的地方明确标记待核实。')
            started = monotonic()
            page.get_by_role('button', name='运行智能体', exact=True).click()
            deadline = started + get_settings().agent_run_timeout_seconds + 30
            last_stage, detail = '', None
            while monotonic() < deadline:
                response = api.get('/agents/runs', params={'conversation_id': conversation['id']}); response.raise_for_status()
                items = response.json()['items']
                if items:
                    detail_response = api.get('/agents/runs/' + items[0]['run_id']); detail_response.raise_for_status()
                    detail = detail_response.json()
                    stage = detail['stage'] + '/' + detail['status']
                    if stage != last_stage:
                        print(json.dumps({'stage': stage, 'elapsed_seconds': round(monotonic() - started)}, ensure_ascii=True), flush=True)
                        last_stage = stage
                    if detail['status'] in ('completed', 'failed', 'cancelled'):
                        break
                page.wait_for_timeout(2000)
            assert detail, '运行未创建'
            report.update(status=detail['status'], stage=detail['stage'], error_code=detail['error_code'],
                harness_version=detail.get('harness_version'), elapsed_seconds=round(monotonic() - started, 2),
                steps=[{'name': step['name'], 'status': step['status'], 'attempts': step['details'].get('attempts'),
                        'repairs': step['details'].get('repairs'), 'normalizations': step['details'].get('normalizations')} for step in detail['steps']])
            assert detail['status'] == 'completed', report
            expect(page.get_by_role('button', name='下载 PDF', exact=True)).to_be_visible(timeout=10000)
            report['checks'].append('real_config_model_completed_all_four_stages')
            assert detail['harness_version'] == '2.0' and all(step['status'] == 'completed' for step in detail['steps'])
            assert all(len(step['details']['skill']['sha256']) == 64 for step in detail['steps'][:3])
            assert '待核实' in detail['document_markdown']
            report['checks'].append('real_skill_packages_and_missing_fact_markers')
            page.locator('.agent-execution > summary').click()
            page.locator('.agent-step-trace').first.locator(':scope > summary').click()
            page.screenshot(path=str(ARTIFACTS / 'live-agent-harness-success.png'), full_page=True)
            for format in ['DOCX', 'PDF']:
                with page.expect_download() as event:
                    page.get_by_role('button', name='下载 ' + format, exact=True).click()
                payload = Path(event.value.path()).read_bytes()
                (ARTIFACTS / ('live-agent-harness.' + format.lower())).write_bytes(payload)
                text = '\n'.join(paragraph.text for paragraph in Document(io.BytesIO(payload)).paragraphs) if format == 'DOCX' else '\n'.join(part.extract_text() for part in PdfReader(io.BytesIO(payload)).pages)
                assert '项目汇报发言稿验收' in text and '待核实' in text
            report['checks'].append('real_document_docx_pdf_content_and_downloads')
            assert not errors, errors
            report.update(result='passed', page_errors=errors)
        finally:
            if report['result'] != 'passed':
                page.screenshot(path=str(ARTIFACTS / 'live-agent-harness-failure.png'), full_page=True)
            browser.close()
finally:
    if fixture:
        if 'env' in globals():
            with Session(engine) as db, db.begin():
                for run in db.scalars(select(AgentRun).where(AgentRun.org_id.in_(env.org_ids), AgentRun.status.in_(['queued', 'running']))):
                    run.cancel_requested = True
            for _ in range(20):
                with Session(engine) as db:
                    active = db.scalar(select(AgentJob.id).where(AgentJob.org_id.in_(env.org_ids), AgentJob.status == 'running'))
                if not active:
                    break
                sleep(.3)
        try:
            next(fixture)
        except StopIteration:
            pass
    api.close(); engine.dispose()
    (ARTIFACTS / 'live-agent-harness-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
