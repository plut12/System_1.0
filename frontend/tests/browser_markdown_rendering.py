# 用含公式、表格、引用和代码块的示例回答，在浏览器核查 Markdown 渲染效果。
from pathlib import Path
from playwright.sync_api import sync_playwright
root = Path(__file__).resolve().parents[2]
fixture = root / 'frontend/tests/browser_workbuddy_integration.py'
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
content = r'''## 海洋结构载荷评估

采用线性波浪理论，波面为 $\\eta(x,t)=a\\cos(kx-\\omega t)$。

\\[
F = \\frac{1}{2}\\rho C_D D |u|u + \\rho C_M \\frac{\\pi D^2}{4}\\dot{u}
\\]

### 参数说明

| 参数 | 含义 | 单位 |
| --- | --- | --- |
| $\\rho$ | 海水密度 | kg/m³ |
| $C_D$ | 阻力系数 | 无量纲 |

> 请根据试验条件校准模型参数。

```python
force = 0.5 * rho * cd * diameter * abs(u) * u
```
'''.replace('\\\\','\\')
ns['MESSAGES']['plain'] = [{'id':'answer-render','role':'assistant','content':content,'status':'complete','created_at':ns['NOW'],'attachments':[]}]
out = root / 'artifacts/frontend-render-review'
out.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width':1280,'height':900})
    page.route('**/api/v1/**', ns['handle'])
    page.on('pageerror', lambda e: print(str(e)))
    page.goto(ns['BASE'] + '/chat/plain')
    page.locator('.assistant-markdown').wait_for(timeout=30000)
    page.evaluate('document.fonts.ready')
    page.screenshot(path=str(out/'after-desktop.png'), full_page=True)
    assert page.locator('.assistant-markdown .katex').count() == 4
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    for width in (375, 768, 1920):
        page.set_viewport_size({'width': width, 'height': 900})
        page.screenshot(path=str(out / f'after-{width}.png'), full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), f'overflow at {width}'
    page.set_viewport_size({'width': 375, 'height': 900})
    button = page.get_by_role('button', name='复制', exact=True)
    assert button.bounding_box()['width'] >= 44
    page.get_by_role('button', name='分享', exact=True).click()
    page.get_by_role('dialog').wait_for()
    page.get_by_role('button', name='关闭', exact=True).click()
    # 挂载实际页面组件，验证流状态切换，无需调用模型。
    page.evaluate("""async () => {
      const {createApp, h, reactive} = await import('/node_modules/.vite/deps/vue.js')
      const {default: MarkdownReply} = await import('/src/components/MarkdownReply.vue')
      const host = document.createElement('div'); host.id = 'render-fixture'; host.style.width = '320px'; document.body.append(host)
      window.mathState = reactive({content: '$x', streaming: true, citationNumbers: [1]})
      createApp({render: () => h(MarkdownReply, window.mathState)}).mount(host)
    }""")
    assert page.locator('#render-fixture .katex').count() == 0
    page.evaluate("window.mathState.content = '$x^2$'; window.mathState.streaming = false")
    page.locator('#render-fixture .katex').wait_for()
    page.evaluate("window.mathState.content = '$$' + Array(80).fill('x^2').join('+') + '$$'")
    page.locator('#render-fixture .math-block').wait_for()
    assert page.locator('#render-fixture .math-block').evaluate('(e) => e.scrollWidth > e.clientWidth')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.keyboard.press('Tab')
    page.locator('#render-fixture .math-block').focus()
    assert page.locator('#render-fixture .math-block').evaluate("e => getComputedStyle(e).outlineStyle") != 'none'
    page.evaluate("window.mathState.content = '长行内公式 $' + Array(300).fill('x').join('') + '$'")
    page.locator('#render-fixture .math-inline').wait_for()
    assert page.locator('#render-fixture .math-inline').evaluate('(e) => e.scrollWidth > e.clientWidth')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not errors, errors
    print('PASS: formula rendering, 375/768/1280/1920 layouts, touch buttons, share modal, stream completion, scrollable long formula, keyboard focus')
    browser.close()




