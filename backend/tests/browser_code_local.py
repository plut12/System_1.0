"""Local-only browser acceptance of an approved code task. Leaves its synthetic fixture in place."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import time
import warnings
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

ORIGIN = 'http://127.0.0.1:15173'
API = '/api/v1'
MODEL = '本机编程 Qwen3.5 9B'
MODEL_ENDPOINT = 'http://host.docker.internal:11434'
ORG = 'haigong'
INPUTS = (b'amount\n17\n39\n', b'amount\n28\n16\n')
GOAL = (
    '用 pandas 将两份 CSV 的 amount 列纵向拼接，所有数据求一个总和。'
    '输出 summary.xlsx，严格只含两格，A1 为 total，A2 为全部数据的总和数字，不写索引。'
    '用 matplotlib 给拼接后的每个数据画一根柱子，按行序号绘制柱状图，输出 chart.png。'
    '只交付上述两个文件。'
)
CHECKS = [dict(name='summary.xlsx', rows=1, columns=1), dict(name='chart.png')]
OUTPUTS = {item['name'] for item in CHECKS}
ERRORS = {
    'CODE_SCOPE', 'CODE_EXPIRED', 'CODE_INPUT_INVALID', 'CODE_BUDGET', 'CODE_SNAPSHOT',
    'CODE_EXPECTATION_MISMATCH', 'TASK_NO_PROGRESS', 'TASK_STEP_LIMIT', 'TASK_CHECKPOINT_CHANGED',
    'SANDBOX_ISOLATION_UNAVAILABLE', 'SANDBOX_DEADLINE', 'CODE_RUNTIME_ERROR', 'CODE_OUTPUT_INVALID',
    'CODE_NAME_ERROR', 'CODE_TYPE_ERROR', 'CODE_FILE_ERROR', 'CODE_SYNTAX_ERROR', 'CODE_IMPORT_ERROR',
    'CODE_KEY_ERROR', 'CODE_VALUE_ERROR', 'EXECUTION_REVOKED', 'TASK_ATTACHMENT_UNAVAILABLE',
}


class CheckFailed(Exception):
    pass


def check(ok, code='CHECK_FAILED'):
    if not ok:
        raise CheckFailed(code)


def ident(value):
    return str(UUID(value))


def response_for(method, path):
    return lambda r: r.request.method == method and r.url == ORIGIN + API + path


def data(response):
    if not response.ok:
        raise CheckFailed(f'HTTP_{int(response.status)}')
    return response.json()


def verify(path):
    if path.name == 'summary.xlsx':
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            check(len(book.worksheets) == 1, 'SHEET_COUNT')
            sheet = book.active
            sheet.calculate_dimension(force=True)
            check((sheet.max_row, sheet.max_column) == (2, 1), 'TABLE_SHAPE')
            check(sheet['A1'].value == 'total', 'TABLE_HEADER')
            check(sheet['A2'].data_type == 'n' and sheet['A2'].value == 100, 'TABLE_SUM')
        finally:
            book.close()
    else:
        from PIL import Image
        with Image.open(path) as picture:
            check(picture.format == 'PNG' and min(picture.size) > 1, 'PNG_FORMAT')
            picture.verify()
        with Image.open(path) as picture:
            lo, hi = picture.convert('L').getextrema()
            check(lo < hi, 'PNG_EMPTY')


class Review:
    def __init__(self):
        self.prefix = 'code_ui_' + uuid4().hex[:16]
        self.names = [f'{self.prefix}_{i}.csv' for i in (1, 2)]
        self.report = dict(prefix=self.prefix, stage='prepare', file_ids={}, conversation_id=None, run_id=None)
        self.directory = None
        self.model_id = None
        self.digest = None
        self.uploads = []
        self.snapshots = []

    def record(self, stage, **fields):
        self.report.update(stage=stage, **fields)
        line = json.dumps(self.report, ensure_ascii=True)
        print(line, flush=True)
        if self.directory is not None:
            with (self.directory / 'review.jsonl').open('a', encoding='ascii') as fp:
                fp.write(line + '\n')

    def prepare(self):
        root = Path(os.environ['CODE_BROWSER_DIR'])
        check(root.is_absolute() and not str(root).startswith(('\\\\', '//')), 'PRIVATE_DIR_REQUIRED')
        dest = root.resolve() / self.prefix
        check(not str(dest).startswith(('\\\\', '//')), 'PRIVATE_DIR_REQUIRED')
        dest.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.directory = dest
        self.record('browser')

    def guard(self, route):
        """Allow UI reads on the exact origin. Deny standard chat runs and unrelated writes."""
        request = route.request
        url = urlsplit(request.url)
        if (url.scheme, url.netloc) != ('http', '127.0.0.1:15173'):
            return route.abort()
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return route.continue_()
        cid, rid = self.report['conversation_id'], self.report['run_id']
        base = API + '/conversations'
        method, path = request.method, url.path
        try:
            if method == 'POST' and path == API + '/auth/login' and self.report['stage'] == 'login':
                if request.post_data_json.get('org_slug', ORG) == ORG:
                    return route.continue_()
                return route.abort()
            if method == 'POST' and path == API + '/auth/refresh':
                return route.continue_()
            if method == 'POST' and path == base and self.model_id and not cid:
                body = request.post_data_json
                if not any(body.get(key) for key in ('project_workspace_id', 'agent_key', 'skill_id', 'knowledge_base_ids')):
                    return route.continue_()
            if cid and method == 'PATCH' and path == f'{base}/{cid}/model':
                if request.post_data_json.get('model_config_id') == self.model_id:
                    return route.continue_()
            if cid and method == 'PATCH' and path == f'{base}/{cid}/mode':
                if request.post_data_json.get('chat_mode') == 'plan':
                    return route.continue_()
            if cid and method == 'POST' and path == API + '/files/chat-attachments' and self.report['stage'] == 'upload':
                return route.continue_()
            if cid and not rid and method == 'POST' and path == f'{base}/{cid}/task-runs':
                body = request.post_data_json
                if (self.report['stage'] == 'submit' and body.get('code_mode') == 'requested'
                        and body.get('content') == GOAL and body.get('code_checks') == CHECKS
                        and not body.get('selection') and not body.get('expected_skill_release_id')
                        and body.get('attachment_ids') == [self.report['file_ids'][n] for n in self.names]):
                    return route.continue_()
            if rid and method == 'POST' and path == API + f'/task-runs/{rid}/respond':
                body = request.post_data_json
                if (self.report['stage'] == 'approve' and self.digest and body.get('decision') == 'allow_code_task'
                        and body.get('confirmation_digest') == self.digest):
                    return route.continue_()
        except Exception:
            pass
        return route.abort()

    def observe(self, response):
        if response_for('POST', '/files/chat-attachments')(response):
            self.uploads.append(response)
        rid = self.report['run_id']
        if rid and response_for('GET', f'/task-runs/{rid}')(response):
            self.snapshots.append(response)

    def capture_uploads(self):
        for response in self.uploads:
            if not response.ok:
                continue
            item = data(response)
            name = item['name']
            if name in self.names and name not in self.report['file_ids']:
                self.report['file_ids'][name] = ident(item['id'])
                self.record('upload')

    def crop(self, locator, name):
        # Hide even transient overlays outside the synthetic task before cropping.
        locator.screenshot(path=str(self.directory / name), animations='disabled',
            style='body * { visibility:hidden !important } .task-run, .task-run * { visibility:visible !important }')

    def run(self, context, timeout, username, password):
        from playwright.sync_api import expect

        context.route('**/*', self.guard)
        context.route_web_socket('**/*', lambda socket: socket.connect_to_server()
            if socket.url.startswith('ws://127.0.0.1:15173/') else socket.close())
        page = context.new_page()
        page.on('response', self.observe)
        page.set_default_timeout(12000)
        expect.set_options(timeout=12000)
        self.record('login')
        page.goto(ORIGIN + '/', wait_until='domcontentloaded')
        page.locator('#login-username').fill(username)
        page.locator('#login-password').fill(password)
        org = page.locator('input[name="org_slug"]:visible')
        if org.count():
            org.fill(ORG)
        with page.expect_response(response_for('GET', '/auth/me')) as profile:
            with page.expect_response(response_for('POST', '/auth/login')) as login:
                page.get_by_role('button', name='登录', exact=True).click()
            check(login.value.ok, 'LOGIN_FAILED')
        check(data(profile.value).get('username') == username, 'TEST_ACCOUNT_MISMATCH')
        expect(page.locator('.chat-composer')).to_be_visible()

        self.record('local_model')
        # Read the model library's own response without probing, modifying or invoking any model.
        with page.expect_response(response_for('GET', '/model-configs')) as models:
            page.goto(ORIGIN + '/models', wait_until='domcontentloaded')
        matches = [m for m in data(models.value)['items'] if m['name'] == MODEL and m['model_type'] == 'chat']
        check(len(matches) == 1 and matches[0]['is_enabled'] and matches[0]['base_url'] == MODEL_ENDPOINT,
              'MODEL_NOT_LOCAL')
        self.model_id = ident(matches[0]['id'])

        self.record('new_chat')
        with page.expect_response(response_for('POST', '/conversations')) as created:
            page.locator('.desktop-sidebar .new-chat').click()
        chat = data(created.value)
        cid = ident(chat['id'])
        self.record('select_model', conversation_id=cid)
        check(not chat.get('project_workspace_id') and not chat.get('agent_key') and not chat.get('skill_id'), 'NOT_PERSONAL')
        page.wait_for_url(ORIGIN + '/chat/' + cid)
        # The initial detail load replaces the draft composer and closes its menus.
        page.wait_for_load_state('networkidle')
        composer = page.locator('.chat-composer')
        expect(composer).to_be_visible()
        select = composer.locator('.composer-model-select')
        if chat.get('model_config_id') != self.model_id:
            search = select.get_by_role('combobox', name='选择对话模型')
            expect(search).to_be_enabled()
            search.click()
            expect(search).to_have_attribute('aria-expanded', 'true')
            option = page.locator('#conversation-model-options .n-base-select-option').filter(has_text=MODEL)
            expect(option).to_be_visible()
            with page.expect_response(response_for('PATCH', f'/conversations/{cid}/model')) as changed:
                option.click()
            check(changed.value.ok, 'MODEL_SELECTION')
        expect(select).to_contain_text(MODEL)

        self.record('plan')
        composer.locator('.composer-mode-context').click()
        with page.expect_response(response_for('PATCH', f'/conversations/{cid}/mode')) as changed:
            page.get_by_role('button', name='规划 Plan', exact=True).click()
        planned = data(changed.value)
        check(planned['model_config_id'] == self.model_id and planned['chat_mode'] == 'plan'
              and not planned.get('project_workspace_id'), 'MODEL_OR_MODE_CHANGED')
        expect(composer.locator('.composer-mode-context')).to_contain_text('规划')
        self.record('code_mode')
        composer.get_by_role('button', name='添加资料', exact=True).click()
        page.get_by_role('menuitem', name='本条使用能力', exact=True).click()
        page.locator('.turn-options button').filter(has=page.get_by_text('沙箱编程', exact=True)).click()
        expect(composer.locator('.turn-selection select')).to_have_value('requested')
        self.record('requirements')
        checks = composer.locator('.delivery-checks')
        checks.locator('summary').click()
        for i, req in enumerate(CHECKS):
            checks.get_by_role('button', name='＋ 添加交付文件', exact=True).click()
            row = checks.locator('.delivery-row').nth(i)
            row.get_by_label(f'文件名 {i+1}', exact=True).fill(req['name'])
            if 'rows' in req:
                row.get_by_label('数据行数', exact=True).fill(str(req['rows']))
                row.get_by_label('列数', exact=True).fill(str(req['columns']))
        expect(checks.locator('.invalid')).to_have_count(0)
        checks.locator('summary').click()
        composer.locator('#chat-input').fill(GOAL)

        self.record('upload')
        try:
            composer.locator('input[aria-label="上传会话附件"]').set_input_files([
                {'name': name, 'mimeType': 'text/csv', 'buffer': raw}
                for name, raw in zip(self.names, INPUTS, strict=True)])
            expect(composer.locator('.draft-attachment')).to_have_count(2)
            expect(composer.locator('.upload-progress')).to_have_count(0)
        finally:
            self.capture_uploads()
        check(len(self.report['file_ids']) == 2, 'UPLOAD_COUNT')
        self.record('submit')
        with page.expect_response(response_for('POST', f'/conversations/{cid}/task-runs')) as submitted:
            composer.get_by_role('button', name='运行沙箱编程', exact=True).click()
        run = data(submitted.value)
        rid = ident(run['id'])
        self.record('approval_card', run_id=rid)
        check(run['conversation_id'] == cid and run['status'] == 'waiting_tool'
              and run['code']['mode'] == 'requested' and run['model_name'] == MODEL, 'UNEXPECTED_TASK')
        pending = run['state']['pending']
        scope = pending['arguments']
        check(pending['name'] == 'sandbox_code' and 'allow_code_task' in pending['allowed_decisions']
              and scope['model'] == MODEL and scope['network'] == 'none' and scope['checks'] == CHECKS
              and run['code']['checks'] == CHECKS and scope['max_runs'] <= 8 and scope['max_seconds'] <= 240
              and scope['step_seconds'] <= 60 and scope['expires_minutes'] <= 15, 'UNEXPECTED_SCOPE')
        check([(f['name'], f['sha256']) for f in scope['inputs']] == [
            (name, hashlib.sha256(raw).hexdigest()) for name, raw in zip(self.names, INPUTS, strict=True)
        ], 'UNEXPECTED_INPUTS')
        self.digest = pending['confirmation_digest']
        check(re.fullmatch('[0-9a-f]{64}', self.digest), 'UNEXPECTED_DIGEST')
        card = page.locator('.assistant-message .task-run')
        expect(card).to_have_count(1)
        approval = card.locator('.task-interrupt')
        for expected in [MODEL, *self.names, 'summary.xlsx', '1 行数据（不含表头）', '1 列', 'chart.png', '无网络']:
            expect(approval).to_contain_text(expected)
        self.crop(approval, 'approval.png')
        self.record('approve')
        with page.expect_response(response_for('POST', f'/task-runs/{rid}/respond')) as decision:
            approval.get_by_role('button', name='允许本任务内自动编程', exact=True).click()
        approved = data(decision.value)
        check(approved['id'] == rid and approved['code']['approval'] == 'task', 'APPROVAL_FAILED')
        self.record('running')
        self.snapshots.clear()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            page.wait_for_timeout(500)
            if not self.snapshots:
                continue
            current = data(self.snapshots[-1])
            self.snapshots.clear()
            check(current['id'] == rid and current['conversation_id'] == cid, 'TASK_CHANGED')
            if current['status'] == 'completed':
                break
            if current['status'] not in ('running', 'queued'):
                error = current.get('last_error_code') or current['code'].get('error')
                raise CheckFailed(error if error in ERRORS else 'TASK_INTERRUPTED')
        else:
            raise CheckFailed('TASK_TIMEOUT')

        self.record('delivery')
        state = current['state']
        files = state['artifacts']
        check(len(files) == 2 and {f['name'] for f in files} == OUTPUTS, 'OUTPUT_NAMES')
        for item in files:
            self.report['file_ids'][item['name']] = ident(item['id'])
        self.record('verify_receipt')
        check(set(state['final_file_ids']) == {f['id'] for f in files} and not current['code']['unknown']
              and len(set(self.report['file_ids'].values())) == 4, 'OUTPUT_RECEIPT')
        check(any(a['name'] == 'run_python' and a['status'] == 'completed' for a in current['actions']),
              'NO_PYTHON_EXECUTION')
        artifacts = card.locator('.task-artifacts')
        expect(artifacts.locator('.artifact-card')).to_have_count(2)
        self.crop(card, 'delivery.png')
        for item in files:
            name = item['name']
            self.record('download_table' if name == 'summary.xlsx' else 'download_chart')
            with page.expect_download() as download:
                artifacts.get_by_role('button', name='下载文件 ' + name, exact=True).click()
            check(download.value.suggested_filename == name, 'DOWNLOAD_NAME')
            target = self.directory / name
            download.value.save_as(target)
            check(0 < target.stat().st_size <= 20 * 1024 * 1024 and
                  hashlib.sha256(target.read_bytes()).hexdigest() == item['sha256'], 'DOWNLOAD_DIGEST')
            verify(target)
        self.record('verified', total=100, png_verified=True, script_versions=len(current['code']['versions']))


def main():
    parser = argparse.ArgumentParser(description='Run a local-only synthetic code task through Chromium. '
        'Provide CODE_TEST_USERNAME and CODE_TEST_PASSWORD in the parent process environment. '
        'Set CODE_BROWSER_DIR to an absolute private directory. No existing data is deleted.')
    parser.add_argument('--timeout', type=int, default=1200, help='Task wait time in seconds (default 1200)')
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    warnings.simplefilter('ignore')
    for key in ('DEBUG', 'PWDEBUG', 'PLAYWRIGHT_DEBUG'):
        os.environ.pop(key, None)
    review = Review()
    try:
        # Remove both variables before importing Playwright or launching its driver and browser.
        try:
            username = os.environ.pop('CODE_TEST_USERNAME')
            password = os.environ.pop('CODE_TEST_PASSWORD')
        except KeyError:
            raise CheckFailed('TEST_ACCOUNT_REQUIRED') from None
        check(username.strip() and password, 'TEST_ACCOUNT_REQUIRED')
        review.prepare()
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=['--disable-background-networking', '--no-proxy-server'])
            try:
                context = browser.new_context(viewport={'width': 1560, 'height': 1200}, locale='zh-CN',
                    reduced_motion='reduce', accept_downloads=True, service_workers='block')
                review.run(context, args.timeout, username, password)
            finally:
                browser.close()
        return 0
    except BaseException as error:
        import traceback
        places = [frame.lineno for frame in traceback.extract_tb(error.__traceback__)
                  if frame.filename == __file__]
        review.report['failure_lines'] = places
        review.report['failure_class'] = type(error).__name__
        code = str(error) if isinstance(error, CheckFailed) else 'BROWSER_CHECK_FAILED'
        try:
            review.record(review.report['stage'], error=code)
        except Exception:
            pass
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
