"""使用受控 API 检查知识库总计的展示，验证总数独立于当前文档分页。"""
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[2]
fixture = ROOT / 'backend/tests/browser_knowledge_batch.py'
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
original_base = ns['base']
# 补入大规模分块和失败统计，供知识库界面验证数字展示。
def base(identifier):
    row = original_base(identifier)
    row.update(chunk_count=12570 if identifier == 'owned' else 0,
               failed_count=2 if identifier == 'owned' else 0,
               total_size_bytes=104857600 if identifier == 'owned' else 0)
    return row
ns['base'] = base
out = ROOT / 'artifacts/knowledge-statistics'
out.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    page.route('**/api/v1/**', ns['handle'])
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.goto('http://127.0.0.1:15173/knowledge')
    stats = page.locator('.knowledge-stats')
    details = page.locator('.knowledge-stat-note')
    expect(details).to_contain_text('12,570')
    expect(details).to_contain_text('100.0 MB')
    expect(page.locator('tbody tr')).to_have_count(20)
    page.locator('.knowledge-documents .n-pagination .n-pagination-item--button').last.click()
    expect(page.locator('tbody tr')).to_have_count(5)
    expect(details).to_contain_text('12,570')
    page.locator('.knowledge-summary').scroll_into_view_if_needed()
    page.screenshot(path=str(out / 'desktop.png'), full_page=True)
    page.get_by_role('button', name='共享只读库', exact=False).click()
    expect(details).to_contain_text('已发布 0 个片段')
    page.get_by_role('button', name='海工资料库', exact=False).click()
    expect(details).to_contain_text('12,570')
    for width in (375, 768, 1920):
        page.set_viewport_size({'width': width, 'height': 1000})
        assert stats.evaluate('e => e.scrollWidth <= e.clientWidth')
        for card in stats.locator('.knowledge-stat').all():
            assert card.bounding_box()['width'] > 45, (width, card.bounding_box())
        page.locator('.knowledge-summary').scroll_into_view_if_needed()
        page.screenshot(path=str(out / f'width-{width}.png'), full_page=True)
    assert not errors, errors
    print('PASS: server totals independent of pagination, library switching/zero values, 375/768/1440/1920 layouts')
    browser.close()

