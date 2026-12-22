"""在普通和专家会话间切换并重载页面，验证浏览器正确恢复各自的草稿。"""
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
root = Path(__file__).resolve().parents[2]
fixture = root / 'frontend/tests/browser_workbuddy_integration.py'
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
out = root / 'artifacts/ui-interaction-improvements'
out.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1366, 'height': 768})
    page.route('**/api/v1/**', ns['handle'])
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto(ns['BASE'] + '/chat/plain')
    text = page.get_by_role('textbox', name='输入内容', exact=True)
    text.fill('请评估海上风电结构的疲劳寿命。')
    page.locator('input[type=file]').first.set_input_files({'name':'资料.txt','mimeType':'text/plain','buffer':b'content'})
    page.get_by_role('checkbox', name='本次读取附件').check()
    expect(page.get_by_role('button', name='基于文件提问', exact=True)).to_be_enabled()
    expect(page.get_by_role('checkbox', name='本次读取附件')).to_be_checked()
    page.locator('.desktop-sidebar a[href="/chat/expert"]').click()
    expert_text = page.get_by_role('textbox', name='输入内容', exact=True)
    expert_text.fill('请检查论文中实验对照是否充分。')
    page.locator('.desktop-sidebar a[href="/chat/plain"]').click()
    expect(text).to_have_value('请评估海上风电结构的疲劳寿命。')
    expect(page.locator('.draft-attachment')).to_have_count(1)
    page.reload()
    expect(text).to_have_value('请评估海上风电结构的疲劳寿命。')
    expect(page.locator('.draft-attachment')).to_have_count(1)
    page.screenshot(path=str(out/'chat-attachments-desktop.png'), full_page=True)
    page.locator('.desktop-sidebar a[href="/chat/expert"]').click()
    expect(expert_text).to_have_value('请检查论文中实验对照是否充分。')
    page.reload()
    expect(expert_text).to_have_value('请检查论文中实验对照是否充分。')
    page.locator('.desktop-sidebar a[href="/chat/plain"]').click()
    expect(page.get_by_role('button', name='基于文件提问', exact=True)).to_be_enabled()
    page.set_viewport_size({'width':375,'height':812})
    expect(page.get_by_role('button', name='基于文件提问', exact=True)).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.screenshot(path=str(out/'chat-attachments-mobile.png'), full_page=True)
    assert not errors, errors
    print('PASS: ordinary + expert draft navigation/reload, attachment recovery, visible save semantics, 375px no whole-page overflow')
    browser.close()
