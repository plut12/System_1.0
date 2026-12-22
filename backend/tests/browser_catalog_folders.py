"""目录同步跨层回归。CATALOG_FOLDERS_WEB_DIST 可指定前端构建目录，默认使用 frontend/dist。"""
import os
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from app.core.config import get_settings

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = 'http://127.0.0.1:15173'
ADMIN = '/api/v1/admin'
PREVIEW = ADMIN + '/catalog-folders/preview'
PUBLISH = ADMIN + '/catalog-folders/publish'
DEFINITIONS = {ADMIN + '/agents', ADMIN + '/skills'}
NAMES = {'证据核对', '报告起草专家', '报告审校专家', '科研报告专家团'}


@pytest.mark.current_experts
def test_browser_reviews_and_republishes_folder_dependencies(environment, tmp_path, monkeypatch):
    dist = Path(os.environ.get('CATALOG_FOLDERS_WEB_DIST', ROOT / 'frontend' / 'dist')).resolve()
    assert (dist / 'index.html').is_file(), '请先构建前端或指定 CATALOG_FOLDERS_WEB_DIST'
    actor = environment.accounts['one_admin']
    client = environment.client('one_admin')
    assert client.get('/api/v1/auth/me').json()['org']['id'] == str(actor.org_id)
    monkeypatch.setattr(get_settings(), 'catalog_folders_root', str(tmp_path))
    folder = tmp_path / str(actor.org_id)
    shutil.copytree(ROOT / 'examples' / 'catalog-folders', folder)
    plans, published, errors = [], [], []
    lists = {}

    def intercept(route):
        # 所有请求均由本地构建文件或当前测试组织的 TestClient 响应。
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        if f'{url.scheme}://{url.netloc}' != ORIGIN:
            errors.append('意外的外部请求')
            return route.abort()
        if path == '/admin/agents-skills':
            return route.fulfill(path=dist / 'index.html', content_type='text/html; charset=utf-8')
        if path.startswith('/assets/'):
            file = (dist / path.lstrip('/')).resolve()
            if file.is_relative_to(dist / 'assets') and file.is_file():
                mime = {'.js': 'text/javascript', '.css': 'text/css'}.get(file.suffix)
                return route.fulfill(path=file, content_type=mime)
        if path == '/api/v1/auth/refresh':
            return route.fulfill(json={'access_token': 'mock'})
        if path == '/api/v1/auth/me':
            return route.fulfill(json={
                'id': str(actor.user_id), 'membership_id': str(actor.member_id),
                'username': 'test', 'display_name': '目录测试管理员', 'authz_version': 1,
                'is_system_admin': True, 'permissions': ['agents:manage', 'skills:manage'],
                'org': {'id': str(actor.org_id), 'name': '目录测试组织'},
            })
        if req.method == 'GET' and path in DEFINITIONS | {PREVIEW, '/api/v1/agents/executors'}:
            result = client.get(path, params=url.query)
        elif req.method == 'POST' and path == PUBLISH:
            assert plans and plans[-1]['directory'] == str(folder)
            assert req.post_data_json == {'expected_digest': plans[-1]['digest']}
            result = client.post(PUBLISH, json=req.post_data_json)
        else:
            errors.append((req.method, path))
            return route.abort()
        assert result.status_code == 200, (path, result.status_code)
        data = result.json()
        if path in DEFINITIONS:
            lists[path] = {row['key']: row for row in data['items']}
        elif path == PREVIEW:
            plans.append(data)
        elif path == PUBLISH:
            published.append(data['published'])
        return route.fulfill(json=data)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(reduced_motion='reduce', service_workers='block')
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/*', intercept)
        page.goto(ORIGIN + '/admin/agents-skills')

        def button(name):
            return page.get_by_role('button', name=name, exact=True)

        def confirm(number):
            button('核对发布范围').click()
            scope = page.get_by_role('region', name='发布范围')
            expect(scope.get_by_role('listitem')).to_have_count(len(NAMES))
            for name in NAMES:
                expect(scope).to_contain_text(name)
            assert len(published) == number - 1
            button('确认发布 4 项').click()
            expect(scope).to_be_hidden()
            assert published == [4] * number

        button('目录同步').click()
        expect(page.get_by_text('新增 4 项 · 更新 0 项')).to_be_visible()
        expect(page.get_by_label('服务器目录', exact=True)).to_have_value(str(folder))
        assert not lists[ADMIN + '/agents']
        confirm(1)
        table = page.locator('.definition-table tbody')
        expect(table.get_by_role('row')).to_have_count(3)
        first_agents = lists[ADMIN + '/agents']
        button('Skill').click()
        expect(table).to_contain_text('证据核对')
        first_skill = lists[ADMIN + '/skills']['evidence-check']

        # 修改临时副本中的引用文件，等待浏览器自动发现两个专家和专家团的连带更新。
        button('目录同步').click()
        expect(page.get_by_text('无变化', exact=True)).to_have_count(4)
        expect(button('核对发布范围')).to_be_disabled()
        marker = '复核所有表格的计量单位。'
        with (folder / 'skills/evidence-check/references/checklist.md').open('a', encoding='utf-8') as file:
            file.write('\n' + marker + '\n')
        expect(page.get_by_text('新增 0 项 · 更新 4 项')).to_be_visible(timeout=12000)
        skill = page.get_by_role('article', name='证据核对')
        skill.get_by_text('查看指令正文').click()
        expect(skill.locator('pre')).to_have_count(2)
        expect(skill.locator('pre').first).to_contain_text(marker)
        expect(skill.locator('pre').last).not_to_contain_text(marker)
        confirm(2)
        expect(table).to_contain_text('证据核对')
        skill_after = lists[ADMIN + '/skills']['evidence-check']
        assert first_skill['id'] == skill_after['id']
        assert first_skill['active_release_id'] != skill_after['active_release_id']
        assert marker in skill_after['instructions']
        button('智能体').click()
        expect(table.get_by_role('row')).to_have_count(3)
        for key in ('report-writer', 'report-reviewer', 'report-team'):
            row = lists[ADMIN + '/agents'][key]
            assert first_agents[key]['id'] == row['id']
            assert first_agents[key]['published_release_id'] != row['published_release_id']
        button('目录同步').click()
        expect(page.get_by_text('无变化', exact=True)).to_have_count(4)
        expect(button('核对发布范围')).to_be_disabled()
        assert not plans[-1]['can_publish'] and published == [4, 4]

        # 使用新目录标识，与原有的 report-writer 并存。插件包的入口仍然由清单指定。
        source = ROOT / 'examples/workbuddy-catalog/plugins/report-writer'
        shutil.copytree(source, folder / 'plugins/workbuddy-writer')
        button('刷新预览').click()
        expect(page.get_by_text('新增 1 项 · 更新 0 项')).to_be_visible()
        plugin = page.get_by_role('article').filter(has_text='plugins/workbuddy-writer/.codebuddy-plugin/plugin.json')
        expect(plugin).to_contain_text('WorkBuddy 插件包 · report-writer · 版本 1.0.0')
        expect(plugin).to_contain_text('入口角色 · report-writer')
        expect(plugin).to_contain_text('私有技能 · report-drafting')
        assert 'workbuddy-writer' not in lists[ADMIN + '/agents']
        button('核对发布范围').click()
        scope = page.get_by_role('region', name='发布范围')
        expect(scope.get_by_role('listitem')).to_have_count(1)
        expect(scope).to_contain_text('workbuddy-writer')
        expect(scope).to_contain_text('私有技能 · report-drafting')
        assert published == [4, 4]
        button('确认发布 1 项').click()
        expect(scope).to_be_hidden()
        expect(table.get_by_role('row')).to_have_count(4)
        row = lists[ADMIN + '/agents']['workbuddy-writer']
        assert row['package_id'] and row['published_release_id']
        button('目录同步').click()
        expect(page.get_by_text('无变化', exact=True)).to_have_count(5)
        expect(plugin).to_contain_text('无变化')
        expect(button('核对发布范围')).to_be_disabled()
        assert not plans[-1]['can_publish'] and published == [4, 4, 1]

        source = ROOT / 'examples/workbuddy-skills/skills/report-checklist'
        shutil.copytree(source, folder / 'skills/report-checklist')
        button('刷新预览').click()
        expect(page.get_by_text('新增 1 项 · 更新 0 项')).to_be_visible()
        independent = page.get_by_role('article', name='报告核对清单')
        title = 'WorkBuddy 独立技能包 · report-checklist · 版本 1.0.0'
        expect(independent).to_contain_text(title)
        entry = next(item for item in plans[-1]['items'] if item['key'] == 'report-checklist')
        info = entry['skill_package']
        assert 'references/checklist.md' in info['resources'] and not info['blockers']
        assert 'report-checklist' not in lists[ADMIN + '/skills']
        resource_label = f"可读资源 · {len(info['resources'])} 项"
        independent.get_by_text(resource_label, exact=True).click()
        expect(independent.get_by_text('references/checklist.md', exact=True)).to_be_visible()
        independent.get_by_text('查看技能包 SHA-256').click()
        expect(independent.get_by_text(info['sha256'], exact=True)).to_be_visible()
        button('核对发布范围').click()
        expect(scope.get_by_role('listitem')).to_have_count(1)
        expect(scope).to_contain_text(title)
        scope.get_by_text(resource_label, exact=True).click()
        expect(scope.get_by_text('references/checklist.md', exact=True)).to_be_visible()
        assert published == [4, 4, 1]
        button('确认发布 1 项').click()
        expect(scope).to_be_hidden()
        button('Skill').click()
        expect(table).to_contain_text('报告核对清单')
        method = lists[ADMIN + '/skills']['report-checklist']
        assert method['package_id'] and method['active_release_id']
        button('目录同步').click()
        expect(page.get_by_text('无变化', exact=True)).to_have_count(6)
        expect(independent).to_contain_text('无变化')
        expect(button('核对发布范围')).to_be_disabled()
        assert not plans[-1]['can_publish'] and published == [4, 4, 1, 1]
        assert not errors, errors
        browser.close()
