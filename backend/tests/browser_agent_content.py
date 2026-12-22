"""使用隔离组织、真实 API 和生产构建，手动运行浏览器验收。"""
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

from tests.browser_catalog_layout_publish import site  # noqa: F401
from tests.browser_research_experts import capture, sign_in
from tests.test_expert_releases import ok
from tests.test_workbuddy_packages import import_package
from tests.test_workbuddy_runtime import team_archive

pytestmark = pytest.mark.current_experts
ROOT = Path(__file__).resolve().parents[2]
BASE = '/api/v1/admin/agents'
SAMPLE = ROOT / '科研专家/01-选题探索类/02-创新点挖掘专家/02-lab-idea-mining.zip'


def test_browser_agent_content(environment, password, site):
    admin = environment.client('one_admin')
    result = ok(import_package(admin, SAMPLE.read_bytes(), 'lab-idea-mining'), 201)
    original = result['agents'][0]
    path = '/api/v1/admin/agents/' + original['id']
    template = 'skills/lab-idea-probe/templates/deliverable.md'
    skill = 'skills/lab-idea-probe/SKILL.md'
    manifest = '.codebuddy-plugin/plugin.json'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = sign_in(browser, environment, password, site, 'one_admin', '/admin/agents-skills')
        page.set_viewport_size({'width': 1440, 'height': 960})
        editor = page.locator('.agent-editor')
        errors, writes = [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: writes.append(request.url.split('?')[0])
                if request.method in ('POST', 'PATCH') and '/admin/' in request.url else None)

        def click(name):
            page.get_by_role('button', name=name, exact=True).click()

        def field(name):
            return editor.get_by_label(name, exact=True)

        def check_size():
            assert editor.evaluate("""el => {
                const box = el.getBoundingClientRect()
                return box.left >= 0 && box.right <= innerWidth + 1 && box.bottom <= innerHeight + 1 &&
                    [...el.querySelectorAll('.edit-pane,.footer,.edit-layout')].filter(x => x.clientWidth)
                      .every(x => x.scrollWidth <= x.clientWidth + 1)
            }""")

        try:
            page.wait_for_load_state('networkidle')
            click('编辑 创新点挖掘专家')
            expect(field('定义名称')).to_have_value(original['name'])
            expect(field('定义标识')).to_be_disabled()
            expect(editor.get_by_role('button', name=template)).to_have_count(1)
            expect(editor.get_by_role('button', name='保存定义')).to_be_enabled()
            check_size()
            capture(editor, 'agent-basic')
            click('流程与技能')
            page.get_by_role('switch', name='按角色预载技能').click()
            click('编辑包内技能')
            expect(field('文件内容 ' + skill)).to_be_in_viewport()
            capture(editor, 'agent-files')
            old_skill = field('文件内容 ' + skill).input_value()
            field('文件内容 ' + skill).fill(old_skill + '\n\n逐项列出反例。')
            click(template)
            field('文件内容 ' + template).fill('# 新版交付模板\n\n候选机制与验证方法')
            click(manifest)
            file = field('文件内容 ' + manifest)
            old = file.input_value()
            file.fill('{')
            click('核对变更')
            expect(editor.get_by_role('alert')).to_contain_text('JSON')
            expect(file).to_have_value('{')
            click('还原本文件')
            expect(file).to_have_value(old)
            click('角色指令')
            full = field('定义指令').input_value() + '\n' + '核对证据。' * 2600
            field('定义指令').fill(full)
            click('卡片与详情')
            click('图标 研究')
            field('示例问题 1').fill('比较 A、B，C\n第二行')
            field('能力说明 1').fill('定位冲突假设')
            field('简短介绍').fill('从错误样例验证竞争性解释')
            click('基本信息')
            field('定义名称').fill('创新机制复核')
            click('核对变更')
            expect(editor.locator('.review')).to_contain_text(template)
            capture(editor, 'agent-review')
            click('返回编辑')
            expect(field('定义指令')).to_have_value(full)
            click('核对变更')
            click('确认保存定义')
            expect(editor).to_have_count(0)
            row = ok(admin.get(path))
            assert row['icon'] == 'flask' and row['instructions'] == full
            assert ok(admin.get(path + '/content'))['preload_enabled']
            assert row['version'] == 2 and row['examples'][0] == '比较 A、B，C\n第二行'
            assert row['published_release_id'] is None and row['abilities'][0] == '定位冲突假设'
            assert len([w for w in writes if w.endswith('/content')]) == 1
            assert not any('/releases' in w or '/publish' in w for w in writes)
            page.reload()
            page.set_viewport_size({'width': 390, 'height': 844})
            click('编辑 创新机制复核')
            expect(field('定义指令')).to_have_value(full)
            expect(editor.get_by_role('button', name=template)).to_have_count(1)
            check_size()
            capture(editor, 'agent-mobile')
            click('编辑包内技能')
            expect(field('文件内容 ' + skill)).to_have_value(old_skill + '\n\n逐项列出反例。')
            click(template)
            expect(field('文件内容 ' + template)).to_have_value('# 新版交付模板\n\n候选机制与验证方法')
            check_size()
            capture(editor, 'agent-files-mobile')
            click('基本信息')
            field('定义名称').fill('暂不提交')
            click('取消')
            click('继续编辑')
            expect(field('定义名称')).to_have_value('暂不提交')
            click('取消')
            click('放弃修改')
            expect(editor).to_have_count(0)
            assert ok(admin.get(path))['version'] == 2
            page.set_viewport_size({'width': 1280, 'height': 800})
            click('编辑 创新机制复核')
            click('另存为')
            field('副本标识').fill('idea-copy')
            field('定义名称').fill('独立副本')
            click('核对变更')
            click('确认另存为')
            expect(editor).to_have_count(0)
            expect(page.get_by_role('switch', name='启用智能体 独立副本')).not_to_be_checked()
            page.goto(site + '/agents')
            click('查看创新机制复核专家')
            detail = page.get_by_role('dialog', name='创新机制复核', exact=True)
            expect(detail).to_contain_text('从错误样例验证竞争性解释')
            expect(detail).to_contain_text('定位冲突假设')
            expect(detail.locator('.expert-avatar img')).to_have_count(0)
            assert not errors, errors
        except Exception:
            if editor.count():
                capture(editor, 'agent-failure')
            raise
        finally:
            browser.close()


def test_member_opens_in_owning_package(environment, password, site):
    admin = environment.client('one_admin')
    team_archive_bytes = team_archive()
    result = ok(import_package(admin, team_archive_bytes), 201)
    lead = next(a for a in result['agents'] if a['source_name'] == 'lead')
    member = next(a for a in result['agents'] if a['source_name'] == 'reviewer')
    url = BASE + '/' + lead['id'] + '/content'
    original = ok(admin.get(url))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = sign_in(browser, environment, password, site, 'one_admin', '/admin/agents-skills')
            page.get_by_role('button', name='编辑 ' + member['name'], exact=True).click()
            editor = page.locator('.agent-editor')
            content = editor.get_by_label('文件内容 agents/reviewer.md', exact=True)
            expect(content).to_be_in_viewport()
            expect(editor.get_by_label('定义名称', exact=True)).to_have_value(lead['name'])
            before = content.input_value()
            content.fill(before + '\n列出缺失证据。')
            editor.get_by_role('button', name='核对变更', exact=True).click()
            editor.get_by_role('button', name='确认保存定义', exact=True).click()
            expect(editor).to_have_count(0)
            after = ok(admin.get(url))
            assert after['package_id'] != original['package_id']
            assert next(f for f in after['files'] if f['role'] == 'reviewer')['text'] == before + '\n列出缺失证据。'
            assert admin.get('/api/v1/admin/capability-packages/' + original['package_id'] + '/archive').content == team_archive_bytes
        finally:
            browser.close()


def test_native_editor_association_and_version(environment, password, site):
    from tests.test_expert_releases import new_agent, preview

    admin = environment.client('one_admin')
    row = new_agent(admin, name='需求确认专家')
    path, body = preview(admin, row, ['read_file'])
    ok(admin.post(path, json=body), 201)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = sign_in(browser, environment, password, site, 'one_admin', '/admin/agents-skills')
            editor = page.locator('.agent-editor')

            def click(name):
                page.get_by_role('button', name=name, exact=True).click()

            click('编辑 需求确认专家')
            click('版本与工具')
            expect(editor.locator('.release')).to_contain_text('read_file')
            click('流程与技能')
            menu = editor.get_by_role('combobox', name='关联 Skill', exact=True)
            menu.click()
            for label in ['文稿提纲规划 · 规划提纲', '文稿正文起草 · 起草正文']:
                page.get_by_text(label, exact=True).last.click()
            editor.locator('.editor-title').click()
            click('上移技能 文稿正文起草')
            expect(editor.locator('.skill').first).to_contain_text('文稿正文起草')
            expect(editor.locator('.manage-skill').first).to_have_attribute('target', '_blank')
            capture(editor, 'agent-runtime')
            click('保存并打开版本管理')
            release = page.locator('.expert-release-dialog')
            expect(release).to_contain_text('read_file')
            expect(release).to_contain_text('定义修订 2')
            expect(release.get_by_role('button', name='发布为默认版本')).to_be_enabled()
            updated = ok(admin.get(BASE + '/' + row['id']))
            assert [s['stage'] for s in updated['skills']] == ['drafting', 'planning']
            assert len(ok(admin.get(path))['items']) == 1
            page.goto(site + '/admin/agents-skills')
            click('新增智能体')
            editor.get_by_label('定义标识').fill('native-new')
            editor.get_by_label('定义名称').fill('阶段梳理')
            click('添加示例问题')
            editor.get_by_label('示例问题 1').fill('核对一项要求')
            click('保存定义')
            expect(page.get_by_role('button', name='编辑 阶段梳理')).to_be_visible()
            assert ok(admin.get(BASE + '?q=native-new'))['items'][0]['examples'] == ['核对一项要求']
        finally:
            browser.close()
