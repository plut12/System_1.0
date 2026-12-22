"""Playwright drives a real compiled admin panel, isolated FastAPI session and scratch directory."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from tests.test_zip_folders import BASE, bind, setup as setup

pytestmark = pytest.mark.current_experts


def test_review_one_zip_entry(environment, setup):
    admin, root = setup
    path, endpoint, item = bind(admin, root)
    dist = Path(os.environ.get('CATALOG_FOLDERS_WEB_DIST', Path(__file__).resolve().parents[2]/'frontend/dist'))
    actor = environment.accounts['one_admin']
    origin = 'http://127.0.0.1:15173'
    errors, posts = [], []

    def handler(route):
        req = route.request
        url = urlsplit(req.url)
        p = url.path
        if not req.url.startswith(origin+'/'):
            return route.abort()
        if p == '/admin/agents-skills':
            return route.fulfill(path=dist/'index.html',content_type='text/html; charset=utf-8')
        if p.startswith('/assets/'):
            asset = (dist/p[1:]).resolve()
            assert asset.is_relative_to((dist/'assets').resolve())
            return route.fulfill(path=asset,content_type={'.js':'text/javascript','.css':'text/css'}.get(asset.suffix))
        if p == '/api/v1/auth/refresh':
            return route.fulfill(json={'access_token': 'isolated'})
        if p == '/api/v1/auth/me':
            return route.fulfill(json=dict(id=str(actor.user_id),membership_id=str(actor.member_id),
                username='test',display_name='测试管理员',authz_version=1,is_system_admin=True,
                permissions=['agents:manage','skills:manage'], org=dict(id=str(actor.org_id),name='测试组织')))
        if req.method == 'GET' and p.startswith(('/api/v1/admin/', '/api/v1/agents/')):
            result = admin.get(p,params=url.query)
        elif req.method == 'POST' and p == endpoint+'/publish':
            posts.append(p)
            result = admin.post(p,json=req.post_data_json)
        else:
            return route.abort()
        return route.fulfill(status=result.status_code, json=result.json())

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={'width':1366,'height':860}, reduced_motion='reduce',
                                permissions=['clipboard-read','clipboard-write'])
        page.route('**/*', handler)
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(origin+'/admin/agents-skills')
        def button(name):
            return page.get_by_role('button',name=name,exact=True)
        button('本地文件 '+item['name']).click()
        expect(page.get_by_text('文件无变化',exact=True)).to_be_visible()
        button('复制路径').click()
        expect(page.get_by_text('已复制本机路径',exact=True)).to_be_visible()
        assert page.evaluate('navigator.clipboard.readText()') == str(path)
        md = path/'agents/writer.md'
        md.write_text(md.read_text(encoding='utf8')+'\n核对开题原始数据。',encoding='utf8')
        expect(page.get_by_text('1 个文件有变化',exact=True)).to_be_visible(timeout=14000)
        page.get_by_text('修改 · agents/writer.md',exact=True).click()
        expect(page.locator('details[open] pre').first).to_contain_text('核对开题原始数据')
        button('核对文件变更').click()
        expect(button('首次发布该专家')).to_be_enabled()
        assert not posts
        page.set_viewport_size({'width':390,'height':800})
        assert page.locator('.zip').evaluate('(e)=>e.scrollWidth<=e.clientWidth+2')
        button('首次发布该专家').click()
        expect(page.get_by_text('文件无变化',exact=True)).to_be_visible()
        assert len(posts)==1 and not errors
        browser.close()
