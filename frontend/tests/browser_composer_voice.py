"""模拟浏览器语音识别事件，检查输入区布局、转写、停止和失败恢复。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
fixture = ROOT / 'frontend/tests/browser_workbuddy_integration.py'
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
OUT = ROOT / 'artifacts/composer-voice'
OUT.mkdir(parents=True, exist_ok=True)
ns['MODELS'][0].update(name='qwen3.8:27b_Q4 · 海工分析长名称模型', model_name='qwen3.8:27b_Q4_K_M_65536')
ns['MODELS'][1].update(name='DeepSeek-V4.1-Flash · 分析与写作', model_name='deepseek-v4.1-flash')
LONG_MODEL = '海况分析模型 ' + 'VeryLongModel' * 8
ns['MODELS'].extend([
    {**ns['MODELS'][1], 'id': 'model-mini', 'name': 'Mini', 'model_name': 'mini'},
    {**ns['MODELS'][1], 'id': 'model-long', 'name': LONG_MODEL, 'model_name': 'long-model'},
])
ns['CHATS']['with-message'] = {**ns['CHATS']['plain'], 'id': 'with-message', 'title': '既有记录'}
ns['MESSAGES']['with-message'] = [{'id': 'existing-message', 'role': 'user', 'content': '一条已保存的记录',
                                   'status': 'complete', 'created_at': ns['NOW'], 'attachments': []}]
report = {'mode': 'real_vue_controlled_http_and_speech_events', 'checks': [], 'layouts': []}


# 为浏览器返回测试权限模式，并将其他请求交给对应场景处理。
def handle(route):
    path = urlsplit(route.request.url).path
    if path.endswith('/permission-options'):
        route.fulfill(json={'allowed_modes': ['default', 'full_access']})
    elif path.endswith('/permission-mode'):
        route.fulfill(json={'permission_mode': 'default', 'permission_revision': 1,
                            'allowed_modes': ['default', 'full_access']})
    elif path == '/api/v1/workspaces':
        route.fulfill(json={'items': [], 'page': 1, 'page_size': 20, 'total': 0})
    else:
        ns['handle'](route)


SPEECH = """(() => {
  window.__sessions = [];
  class Recognition {
    constructor() { window.__sessions.push(this); }
    start() { this.onstart?.(); }
    stop() { this.stopped = true; }
    abort() { this.aborted = true; }
    result(rows) { this.onresult?.({ results: rows.map(([transcript, isFinal]) => ({0: {transcript}, isFinal})) }); }
  }
  window.SpeechRecognition = Recognition;
  window.webkitSpeechRecognition = Recognition;
})()"""


# 把已通过的界面检查加入本轮报告。
def check(name):
    report['checks'].append(name)


# 核对语音与提交控件位于可视区域内。
def assert_layout(page, label, layered=False):
    expect(page.locator('.composer-voice')).to_be_in_viewport()
    expect(page.locator('.composer-submit')).to_be_in_viewport()
    layout = page.evaluate("""() => {
      const rect = selector => {const r = document.querySelector(selector).getBoundingClientRect();
        return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width};};
      return {viewport:innerWidth, overflow:document.documentElement.scrollWidth > innerWidth,
        composer:rect('.chat-composer'),add:rect('.composer-add'),permission:rect('.permission-mode'),
        model:rect('.composer-model-select'),voice:rect('.composer-voice'),send:rect('.composer-submit')};
    }""")
    assert not layout['overflow'], (label, layout)
    if layered:
        footer = page.get_by_role('group', name='会话工作空间与执行权限')
        expect(footer.locator('.permission-mode')).to_have_count(1)
        expect(footer.locator('.ws-trigger')).to_have_count(1)
        assert footer.bounding_box()['y'] >= layout['composer']['bottom'] - 1, (label, layout)
        assert layout['permission']['top'] >= layout['send']['bottom'], (label, layout)
    else:
        expect(page.locator('.composer-tools .permission-mode')).to_have_count(1)
        assert layout['add']['right'] <= layout['permission']['left'] + 1, (label, layout)
        assert abs(layout['add']['top'] - layout['permission']['top']) < 10, (label, layout)
    assert layout['model']['right'] <= layout['voice']['left'] + 1, (label, layout)
    assert layout['voice']['right'] <= layout['send']['left'] + 1, (label, layout)
    for key in ('add', 'permission', 'model', 'voice', 'send'):
        assert layout[key]['left'] >= layout['composer']['left'], (label, key, layout)
        assert layout[key]['right'] <= layout['composer']['right'], (label, key, layout)
    report['layouts'].append({'label': label, **layout})


def check_model_width(page):
    trigger = page.locator('.composer-model-select')
    voice = page.locator('.composer-voice')
    send = page.locator('.composer-submit')
    menu = page.locator('.composer-model-menu')
    search = page.get_by_role('combobox', name='选择对话模型', exact=True)

    def choose(query, label):
        trigger.click()
        search.fill(query)
        menu.locator('.n-base-select-option').filter(has_text=label).click()
        expect(trigger.locator('.composer-model-current')).to_contain_text(label)

    choose('Mini', 'Mini')
    short = trigger.bounding_box()
    right = [voice.bounding_box()['x'], send.bounding_box()['x']]
    assert short['width'] < 90, short
    trigger.click()
    expect(menu).to_be_visible()
    short_menu = menu.bounding_box()
    assert abs(short_menu['x'] + short_menu['width'] - short['x'] - short['width']) < 2
    search.fill('VeryLongModel')
    assert abs(trigger.bounding_box()['width'] - short['width']) < 1
    menu.locator('.n-base-select-option').filter(has_text=LONG_MODEL).click()
    expect(trigger.locator('.composer-model-current')).to_have_text(LONG_MODEL)
    long = trigger.bounding_box()
    assert short['width'] + 80 < long['width'] <= 258, (short, long)
    assert abs(long['x'] + long['width'] - short['x'] - short['width']) < 1
    assert [voice.bounding_box()['x'], send.bounding_box()['x']] == right
    assert trigger.locator('.composer-model-current').evaluate('label => label.scrollWidth > label.clientWidth')
    expect(trigger).to_have_attribute('title', f'{LONG_MODEL} · long-model · API')
    trigger.click()
    expect(menu).to_be_visible()
    long_menu = menu.bounding_box()
    assert abs(long_menu['width'] - short_menu['width']) < 1
    assert abs(long_menu['x'] + long_menu['width'] - long['x'] - long['width']) < 2
    page.keyboard.press('Escape')
    choose('qwen3.8', 'qwen3.8:27b_Q4')
    check('selected_model_width_grows_left_and_menu_width_stays_independent')


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce')
    page.add_init_script(SPEECH)
    page.route('**/api/v1/**', handle)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto(ns['BASE'])
        page.wait_for_load_state('networkidle')
        assert_layout(page, 'landing-1440', layered=True)
        page.set_viewport_size({'width': 375, 'height': 812})
        assert_layout(page, 'landing-375', layered=True)
        footer = page.get_by_role('group', name='会话工作空间与执行权限')
        workspace = footer.locator('.ws-trigger')
        permission = footer.locator('.permission-mode')
        mode = page.locator('.composer-mode-context')
        workspace.click()
        expect(page.get_by_role('dialog', name='选择工作空间')).to_be_visible()
        mode.click()
        expect(mode).to_have_attribute('aria-expanded', 'true')
        expect(workspace).to_have_attribute('aria-expanded', 'false')
        permission.click()
        expect(permission).to_have_attribute('aria-expanded', 'true')
        mode.click()
        expect(mode).to_have_attribute('aria-expanded', 'true')
        expect(permission).to_have_attribute('aria-expanded', 'false')
        workspace.press('ArrowDown')
        expect(page.get_by_role('searchbox', name='搜索工作空间')).to_be_focused()
        page.keyboard.press('Escape')
        expect(workspace).to_be_focused()
        mode.click()
        expect(page.get_by_role('dialog', name='选择模式')).to_be_visible()
        expect(page.locator('.composer-add')).to_have_attribute('aria-expanded', 'false')
        permission.click()
        expect(page.get_by_role('dialog', name='执行权限设置')).to_be_visible()
        expect(mode).to_have_attribute('aria-expanded', 'false')
        permission.press('Escape')
        expect(permission).to_be_focused()
        expect(permission).to_have_attribute('aria-expanded', 'false')
        check('landing_context_row_exclusive_panels_and_keyboard_focus')
        page.goto(ns['BASE'] + '/chat/with-message')
        expect(page.locator('.message-item')).to_have_count(1)
        page.set_viewport_size({'width': 1440, 'height': 960})
        assert_layout(page, 'existing-message-1440')
        expect(page.locator('.ws-trigger')).to_have_count(0)
        check('existing_conversation_keeps_inline_controls')
        page.goto(ns['BASE'] + '/chat/plain')
        page.wait_for_load_state('networkidle')
        text = page.get_by_role('textbox', name='输入内容', exact=True)
        expect(page.get_by_role('button', name='执行权限：默认权限', exact=True)).to_be_enabled()
        check_model_width(page)
        for width in (1440, 1024, 768, 640, 390, 320):
            page.set_viewport_size({'width': width, 'height': 960 if width > 640 else 844})
            assert_layout(page, f'ask-{width}', layered=True)
        check('new_chat_context_below_composer_at_six_viewports')
        page.screenshot(path=str(OUT / 'mobile-320.png'), full_page=True)

        page.locator('.composer-model-select').click()
        expect(page.locator('.composer-model-menu')).to_be_visible()
        menu = page.locator('.composer-model-menu').bounding_box()
        assert menu['x'] >= 0 and menu['x'] + menu['width'] <= 320, {'menu': menu, 'dom': page.locator('.composer-model-menu').evaluate('(el) => ({translate:getComputedStyle(el).translate,style:el.getAttribute("style"),parent:el.parentElement.outerHTML.slice(0,1800)})')}
        expect(page.locator('.composer-model-menu .composer-model-provider').first).to_have_text('API')
        page.screenshot(path=str(OUT / 'model-mobile-320.png'), full_page=True)
        page.get_by_role('combobox', name='选择对话模型', exact=True).fill('DeepSeek')
        expect(page.locator('.n-base-select-option')).to_have_count(1)
        page.locator('.n-base-select-option').click()
        expect(page.locator('.composer-model-select')).to_contain_text('DeepSeek')
        assert ns['CHATS']['plain']['model_config_id'] == 'model-2'
        check('model_menu_fits_320px_and_search_selection_work')

        page.set_viewport_size({'width': 1440, 'height': 960})
        page.get_by_role('button', name='执行权限：默认权限', exact=True).click()
        expect(page.get_by_role('switch', name='允许完全访问', exact=True)).to_be_visible()
        text.click()
        text.fill('海工项目：')
        text.evaluate('(el) => el.setSelectionRange(el.value.length, el.value.length)')
        page.get_by_role('button', name='语音输入', exact=True).click()
        expect(page.get_by_role('button', name='停止语音输入', exact=True)).to_have_attribute('aria-pressed', 'true')
        expect(page.locator('.composer-submit')).to_be_disabled()
        expect(page.get_by_role('button', name='增强提示词', exact=True)).to_be_disabled()
        page.evaluate("window.__sessions.at(-1).result([['请分析海上风电', false]])")
        expect(text).to_have_value('海工项目：')
        expect(page.locator('.composer-speech-status')).to_contain_text('请分析海上风电')
        page.evaluate("window.__sessions.at(-1).result([['请分析海上风电', true]])")
        expect(text).to_have_value('海工项目：请分析海上风电')
        page.screenshot(path=str(OUT / 'voice-listening-desktop.png'), full_page=True)
        page.get_by_role('button', name='停止语音输入', exact=True).click()
        expect(page.locator('.composer-speech-status')).to_contain_text('正在完成识别')
        page.evaluate("window.__sessions.at(-1).result([['请分析海上风电结构。', true]]); window.__sessions.at(-1).onend()")
        expect(text).to_have_value('海工项目：请分析海上风电结构。')
        expect(page.locator('.composer-submit')).to_be_enabled()
        expect(page.locator('.message-item')).to_have_count(0)
        check('speech_interim_final_stop_final_result_and_no_auto_send')

        text.focus()
        text.press('Control+d')
        expect(page.locator('.composer-speech-status')).to_be_visible()
        page.evaluate('() => { window.__lateResult = window.__sessions.at(-1).onresult }')
        text.fill('手动修改后保留')
        expect(page.locator('.composer-speech-status')).to_have_count(0)
        page.evaluate("window.__lateResult({results:[{0:{transcript:'过期识别'},isFinal:true}]})")
        expect(text).to_have_value('手动修改后保留')
        check('ctrl_d_shortcut_and_manual_edit_invalidate_late_result')

        for code, message in [('not-allowed', '麦克风权限'), ('network', '连接失败'), ('audio-capture', '未检测到')]:
            page.get_by_role('button', name='语音输入', exact=True).click()
            page.evaluate('(code) => window.__sessions.at(-1).onerror({error:code})', code)
            expect(page.locator('.composer-speech-error')).to_contain_text(message)
            expect(text).to_have_value('手动修改后保留')
            expect(page.locator('.composer-submit')).to_be_enabled()
        check('permission_network_device_errors_keep_draft_and_allow_retry')

        page.get_by_role('button', name='语音输入', exact=True).click()
        page.evaluate('() => { window.__lateResult = window.__sessions.at(-1).onresult }')
        page.locator('.desktop-sidebar a[href="/chat/expert"]').click()
        expect(page.locator('.composer-agent-context')).to_contain_text('论文写作专家')
        page.evaluate("window.__lateResult({results:[{0:{transcript:'旧会话语音'},isFinal:true}]})")
        expect(text).to_have_value('')
        expect(page.locator('.composer-speech-status')).to_have_count(0)
        check('switching_to_expert_cancels_old_recognition_without_draft_leak')
        for width in (1440, 390, 320):
            page.set_viewport_size({'width': width, 'height': 960 if width > 640 else 844})
            assert_layout(page, f'expert-{width}')
        page.get_by_role('button', name='语音输入', exact=True).click()
        page.evaluate("window.__sessions.at(-1).result([['检查论文实验设计', true]])")
        expect(text).to_have_value('检查论文实验设计')
        page.screenshot(path=str(OUT / 'expert-voice-320.png'), full_page=True)
        text.press('Escape')
        expect(page.locator('.composer-speech-status')).to_have_count(0)
        check('expert_speech_and_320px_layout_escape_stop')

        page.set_viewport_size({'width': 1440, 'height': 960})
        page.locator('.conversation-composer').evaluate("el => el.style.width = '420px'")
        assert_layout(page, 'expert-420px-pane-on-desktop')
        page.screenshot(path=str(OUT / 'split-pane-420.png'), full_page=True)
        check('desktop_narrow_pane_uses_container_width')

        page.locator('.desktop-sidebar a[href="/chat/plain"]').click()
        expect(text).to_have_value('手动修改后保留')
        page.locator('.conversation-composer').evaluate("el => el.style.removeProperty('width')")
        page.locator('.composer-model-select').click()
        page.screenshot(path=str(OUT / 'model-desktop.png'), full_page=True)
        page.keyboard.press('Escape')
        page.screenshot(path=str(OUT / 'composer-desktop.png'), full_page=True)
        page.locator('.conversation-composer').screenshot(path=str(OUT / 'composer-detail.png'))
        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            page.locator('input[type=file]').first.set_input_files({'name': '资料.txt', 'mimeType': 'text/plain', 'buffer': b'content'})
            page.get_by_role('checkbox', name='本次读取附件').check()
            expect(page.get_by_role('button', name='基于文件提问', exact=True)).to_be_enabled()
            assert_layout(page, f'attachment-{width}', layered=True)
        check('attachments_save_and_long_model_fit_mobile')

        unsupported = browser.new_page(viewport={'width': 390, 'height': 844})
        unsupported.route('**/api/v1/**', handle)
        unsupported.add_init_script('window.SpeechRecognition = undefined; window.webkitSpeechRecognition = undefined;')
        unsupported.goto(ns['BASE'] + '/chat/plain')
        unsupported.wait_for_load_state('networkidle')
        unsupported.get_by_role('button', name='语音输入', exact=True).click()
        expect(unsupported.locator('.composer-speech-error')).to_contain_text('不支持语音输入')
        check('unsupported_browser_has_clear_feedback')
        unsupported.close()
        assert not errors, errors
        assert not ns['STARTS'] and not ns['CREATES'], 'Voice input must not start a run or create a conversation'
        check('no_javascript_errors_or_automatic_runs')
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        page.screenshot(path=str(OUT / 'failure.png'), full_page=True)
        raise
    finally:
        browser.close()
        (OUT / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({'result': report['result'], 'checks': report['checks']}, ensure_ascii=True))
