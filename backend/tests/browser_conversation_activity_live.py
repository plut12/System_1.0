"""在隔离组织写入运行记录，通过真实 API 验证浏览器侧栏显示相应的会话状态。

只插入模拟运行状态的记录，不入队可执行任务。
"""
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.integrations.cache import cache
from app.models.agents import AgentRun
from app.models.entities import Message
from app.models.tasks import TaskRun
from tests.legacy_experts import seed_academic_experts
from tests.conftest import environment
from tests.test_conversation_activity import record

out = Path(__file__).resolve().parents[2] / 'artifacts/conversation-activity'
out.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'mode': 'real_http_postgres_isolated_org_no_jobs_or_model', 'checks': []}
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Activity-fixture-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=20,
                   headers={'Origin': 'http://127.0.0.1:15173'})
errors, model_calls = [], []
leases = []


# 检查活动接口响应是否成功并返回 JSON 数据。
def checked(response):
    response.raise_for_status()
    return response.json()


try:
    env = next(fixture)
    account = env.accounts['one_admin']
    with Session(engine) as db, db.begin():
        seed_academic_experts(db, account.org_id)
    credentials = checked(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + credentials['access_token']
    model = checked(api.post('/model-configs', json={'name': '不运行的状态验证模型', 'model_type': 'chat', 'provider': 'ollama',
            'base_url': 'http://127.0.0.1:19999', 'model_name': 'not-called', 'max_tokens': 4096, 'is_default': True}))
    convs = {kind: checked(api.post('/conversations', json={'title': title, 'model_config_id': model['id'],
             'agent_key': 'academic-paper' if kind == 'agent' else None})) for kind, title in [
                 ('view', '当前正在查看'), ('ask', '真实问答后台执行'), ('skill', '真实技能后台执行'),
                 ('plan', '真实规划等待确认'), ('agent', '真实学术专家执行')]}
    template = next(item for item in checked(api.get('/academic/templates'))['items'] if item['task'] == 'paper')
    project = checked(api.post('/academic/projects', json={'conversation_id': convs['agent']['id'], 'agent_key': 'academic-paper',
             'template_version_id': template['version_id'], 'title': '状态验收项目', 'fields': {}, 'target_length': 6000}))
    runs = {}
    with Session(engine) as db, db.begin():
        for kind in ('ask', 'skill', 'plan', 'agent'):
            answer = record(db, account, convs[kind]['id'], status='streaming',
                            details={'skill': {'id': str(uuid4())}} if kind == 'skill' else {})
            runs[kind] = answer.id
            if kind == 'plan':
                db.add(TaskRun(id=answer.id, org_id=account.org_id, owner_id=account.member_id,
                    conversation_id=UUID(convs[kind]['id']), model_config_id=UUID(model['id']), client_request_id=uuid4(),
                    request_digest='fixture', model_snapshot={}, request={}, state={}, status='waiting_plan',
                    stage='waiting_plan', event_sequence=2))
            if kind == 'agent':
                db.add(AgentRun(id=answer.id, org_id=account.org_id, owner_id=account.member_id,
                    conversation_id=UUID(convs[kind]['id']), project_id=UUID(project['id']), agent_key='academic-paper',
                    client_request_id=uuid4(), request_digest='fixture', model_config_id=UUID(model['id']), model_snapshot={},
                    brief={}, title='状态验收任务', status='running', started_at=datetime.now(UTC), event_sequence=2))
    for kind in ('ask', 'skill'):
        key = f"hg:v1:chat-run:{account.org_id}:{convs[kind]['id']}"
        value = str(runs[kind])
        assert cache.set(key, value, nx=True, ex=600)
        leases.append((key, value))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 1000})

        # 将登录限定在本次活动验收创建的组织。
        def login_org(route):
            data = route.request.post_data_json
            data['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(data))

        # 在桌面侧栏定位指定运行种类对应的会话链接。
        def link(kind):
            return page.locator('.desktop-sidebar a[href="/chat/' + convs[kind]['id'] + '"]')

        page.route('**/api/v1/auth/login', login_org)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: model_calls.append(request.url) if request.method == 'POST' and request.url.endswith('/runs') else None)
        try:
            page.goto('http://127.0.0.1:15173/')
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.desktop-sidebar')).to_be_visible(timeout=30000)
            page.goto('http://127.0.0.1:15173/chat/' + convs['view']['id'])
            for kind in ('ask', 'skill', 'agent'):
                expect(link(kind).get_by_role('img', name='正在执行', exact=True)).to_be_visible()
            expect(link('plan').get_by_role('img', name='等待确认计划', exact=True)).to_be_visible()
            report['checks'].append('real_batch_endpoint_shows_ask_skill_plan_and_academic_durable_states')

            with Session(engine) as db, db.begin():
                for kind, ident in runs.items():
                    answer = db.get(Message, ident)
                    answer.status = 'complete'
                    answer.run_details = {**answer.run_details, '_finished_at': datetime.now(UTC).isoformat()}
                    if kind == 'plan':
                        task = db.get(TaskRun, ident)
                        task.status, task.event_sequence, task.finished_at = 'completed', 10, datetime.now(UTC)
                    if kind == 'agent':
                        agent = db.get(AgentRun, ident)
                        agent.status, agent.event_sequence, agent.finished_at = 'completed', 10, datetime.now(UTC)
            for kind in runs:
                expect(link(kind).get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible(timeout=8000)
            report['checks'].append('background_database_completion_updates_sidebar_without_visiting_or_running_model')

            page.reload()
            for kind in runs:
                expect(link(kind).get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
            report['checks'].append('real_persisted_completion_and_local_unread_receipts_survive_browser_reload')

            link('ask').click()
            expect(page.locator('.user-message')).to_have_count(1)
            expect(link('ask').locator('.conversation-activity-icon')).to_have_count(0)
            expect(link('agent').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
            page.reload()
            expect(link('ask').locator('.conversation-activity-icon')).to_have_count(0)
            report['checks'].append('successful_real_conversation_read_clears_only_its_result_and_persists_read_receipt')

            summary = checked(api.get('/conversations/activity', params=[('ids', item['id']) for item in convs.values()]))
            assert {item['kind'] for item in summary['items']} == {'ask', 'skill', 'plan', 'agent'}
            assert all(item['status'] == 'completed' and item['finished_at'] for item in summary['items'])
            assert not errors and not model_calls
            report['checks'].append('real_summary_has_only_metadata_and_no_automatic_model_or_worker_job_was_created')

            with Session(engine) as db, db.begin():
                answer = db.get(Message, runs['skill'])
                answer.status, answer.run_details = 'streaming', {'skill': {'id': str(uuid4())}}
            with page.expect_response(lambda response: '/conversations/activity?' in response.url):
                page.evaluate('window.dispatchEvent(new Event("focus"))')
            expect(link('skill').get_by_role('img', name='正在执行', exact=True)).to_be_visible()
            key, value = leases[1]
            cache.eval("if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0", 1, key, value)
            expect(link('skill').get_by_role('img', name='执行失败，未查看', exact=True)).to_be_visible(timeout=8000)
            with Session(engine) as db:
                assert db.get(Message, runs['skill']).status == 'streaming'
            assert not errors and not model_calls
            report['checks'].append('lost_real_ask_lease_becomes_failure_without_infinite_spinner_database_write_or_resubmission')
            report['result'] = 'passed'
        finally:
            if report['result'] != 'passed':
                page.screenshot(path=str(out / 'live-failure.png'), full_page=True)
            browser.close()
finally:
    for key, value in leases:
        cache.eval("if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0", 1, key, value)
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
    if report['result'] != 'passed':
        report['result'] = 'failed'
    report['errors'] = errors
    (out / 'live-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
