"""Run explicitly in an isolated test DB after building the web UI."""
import os
import socket
import threading
from pathlib import Path
from time import monotonic, sleep

import pytest
import uvicorn
from playwright.sync_api import sync_playwright
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles

from app.core.config import get_settings
from app.main import app


@pytest.fixture
def site(monkeypatch):
    dist = Path(os.environ.get('HAIGONG_TEST_WEB_DIST') or Path(__file__).resolve().parents[2] / 'frontend' / 'dist')
    static = StaticFiles(directory=dist)

    async def serve(scope, receive, send):
        if scope['path'].startswith(('/api/', '/health')):
            await app(scope, receive, send)
        elif scope['path'].startswith('/assets/'):
            await static(scope, receive, send)
        else:
            await FileResponse(dist / 'index.html')(scope, receive, send)

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        base = f'http://127.0.0.1:{sock.getsockname()[1]}'
        settings = get_settings()
        monkeypatch.setattr(settings, 'allowed_origins', [*settings.allowed_origins, base])
        server = uvicorn.Server(uvicorn.Config(serve, log_level='error', lifespan='off', access_log=False))
        worker = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 10
            while not server.started and monotonic() < deadline:
                sleep(.05)
            assert server.started
            yield base
        finally:
            server.should_exit = True
            worker.join(10)


def test_browser_publishes_a_category_for_one_org(environment, password, site):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)

        def open_page(name, route):
            account = environment.accounts[name]
            context = browser.new_context(base_url=site, viewport={'width': 1440, 'height': 980})
            sign_in = context.request.post('/api/v1/auth/login', headers={'Origin': site}, data={
                'username': account.username, 'org_slug': account.org_slug, 'password': password})
            assert sign_in.status == 200
            page = context.new_page()
            page.set_default_timeout(10000)
            page.goto(route)
            return page

        editor = open_page('one_admin', '/admin/catalog-layout')

        def click(name):
            editor.get_by_role('button', name=name, exact=True).first.click()

        click('新建横向分类')
        editor.get_by_placeholder('请输入板块名称').fill('隔离验收')
        click('添加内容')
        editor.locator('.cle-choice input:enabled').first.check()
        click('添加 1 项')
        with editor.expect_response('**/admin/catalog-layouts/agents/draft') as save:
            click('保存草稿')
        assert save.value.status == 200
        member = open_page('one_member', '/agents')
        member.get_by_text('文稿生成', exact=True).first.wait_for()
        assert not member.get_by_role('button', name='隔离验收').count()
        click('检查变更')
        editor.locator('textarea[placeholder*="本次调整"]').fill('隔离测试')
        with editor.expect_response('**/admin/catalog-layouts/agents/publish') as publish:
            click('确认发布')
        assert publish.value.status == 200
        member.reload()
        member.get_by_role('button', name='隔离验收', exact=True).click()
        member.get_by_text('文稿生成', exact=True).first.wait_for()
        assert not member.locator('a[href*="/admin/catalog-layout"]').count()
        other = open_page('two_member', '/agents')
        other.get_by_text('文稿生成', exact=True).first.wait_for()
        assert not other.get_by_role('button', name='隔离验收').count()
        browser.close()
