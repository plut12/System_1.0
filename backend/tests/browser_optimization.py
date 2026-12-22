"""向 Markdown 组件连续推送长文本，测量流式渲染次数和浏览器长任务。"""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

OUTPUT = Path(__file__).resolve().parents[2] / 'docs/optimization-implementation-2026-11-15'
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1280, 'height': 900})
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto('http://127.0.0.1:15173/login')
    result = page.evaluate('''async () => {
      const code = await (await fetch('/src/components/MarkdownReply.vue')).text()
      const vueUrl = code.match(/from ["']([^"']*\\/vue\\.js[^"']*)["']/)?.[1]
      if (!vueUrl) throw new Error('Vite Vue import could not be located')
      const { createApp, ref, h, nextTick } = await import(vueUrl)
      const { default: MarkdownReply } = await import('/src/components/MarkdownReply.vue')
      const host = document.createElement('div'); document.body.append(host)
      const base = '# 长文回归\\n\\n' + '波浪载荷与疲劳分析，保留材料来源。\\n\\n'.repeat(1500)
      const content = ref(base), streaming = ref(true)
      let renders = 0
      const longTasks = []
      const observer = new PerformanceObserver(list => { for (const item of list.getEntries()) longTasks.push(item.duration) })
      observer.observe({entryTypes: ['longtask']})
      const app = createApp({setup: () => () => h(MarkdownReply, {content: content.value, streaming: streaming.value, onRendered: () => renders++})})
      app.mount(host)
      const started = performance.now()
      for (let index = 0; index < 120; index++) {
        content.value = base + '\\n进度 ' + index
        await new Promise(requestAnimationFrame)
      }
      const duringStream = renders
      content.value += '\\nFINAL_COMPLETE\\n<script>window.markdownExecuted = true<\\/script>'
      streaming.value = false
      await nextTick(); await nextTick()
      if (!host.textContent.includes('FINAL_COMPLETE')) throw new Error('Final content was truncated')
      if (window.markdownExecuted) throw new Error('Raw HTML was executed')
      app.unmount(); host.remove()
      await new Promise(resolve => setTimeout(resolve, 250))
      observer.disconnect()
      return {updates: 120, characters: content.value.length, stream_renders: duringStream, total_renders: renders,
        elapsed_ms: Math.round(performance.now()-started), long_tasks: longTasks.length,
        max_long_task_ms: Math.round(Math.max(0, ...longTasks)), final_complete: true, raw_html_blocked: true}
    }''')
    assert result['stream_renders'] < 60, result
    assert not errors, errors
    (OUTPUT / 'markdown-browser-performance.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))
    browser.close()
