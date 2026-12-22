"""以真实指针和键盘事件检查展开宽度、收起阈值和公共布局。"""
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.browser_project_workspaces import isolated_http, workbench

pytestmark = pytest.mark.current_experts


def test_desktop_sidebar_resize_and_collapse(isolated_http, workbench):
    page, _ = workbench
    sidebar = page.locator('.desktop-sidebar')
    main = page.locator('.main-shell')
    handle = page.get_by_role('separator', name='调整侧栏宽度')
    expand = page.get_by_role('button', name='展开侧栏', exact=True)
    collapse = page.get_by_role('button', name='收起侧栏', exact=True)
    width_preference = 'haigong:desktop-sidebar-width'

    def columns(width):
        viewport = page.viewport_size['width']
        expect(main).to_have_css('width', f'{viewport - width}px')
        assert main.bounding_box()['x'] == width
        if width:
            expect(sidebar).to_have_css('width', f'{width}px')
        else:
            expect(sidebar).to_be_hidden()
        assert page.evaluate('document.documentElement.scrollWidth === innerWidth')

    def start_drag():
        box = handle.bounding_box()
        y = box['y'] + 160
        page.mouse.move(box['x'] + box['width'] / 2, y)
        page.mouse.down()
        return y

    columns(360)
    assert page.evaluate('(key) => localStorage.getItem(key)', width_preference) is None
    expect(handle).to_have_attribute('aria-valuemin', '240')
    expect(handle).to_have_attribute('aria-valuemax', '360')
    y = start_drag()
    page.mouse.move(490, y)
    columns(360)
    page.mouse.move(300, y)
    columns(300)
    page.mouse.up()
    expect(handle).to_have_attribute('aria-valuenow', '300')
    page.reload()
    columns(300)

    y = start_drag()
    page.mouse.move(240, y)
    columns(240)
    page.mouse.move(120, y)
    columns(240)
    page.mouse.move(119, y)
    columns(0)
    page.mouse.move(150, y)
    columns(0)
    page.mouse.move(151, y)
    columns(240)
    page.mouse.move(119, y)
    columns(0)
    page.mouse.up()
    expect(handle).to_have_count(0)
    expect(expand).to_be_focused()
    expand.click()
    columns(300)

    y = start_drag()
    page.mouse.move(119, y)
    columns(0)
    page.keyboard.press('Escape')
    columns(300)
    page.mouse.up()
    assert page.evaluate('(key) => localStorage.getItem(key)', width_preference) == '300'

    handle.focus()
    handle.press('Home')
    columns(240)
    handle.press('ArrowRight')
    columns(250)
    handle.press('End')
    columns(360)
    handle.press('Enter')
    columns(0)
    expect(expand).to_be_focused()
    expand.click()
    columns(360)

    for viewport in (1440, 1024, 761):
        page.set_viewport_size({'width': viewport, 'height': 900})
        for path in ('/', '/agents', '/files', '/knowledge'):
            page.goto(isolated_http + path)
            columns(360)
            expect(collapse).to_be_visible()

    page.set_viewport_size({'width': 1440, 'height': 900})
    page.goto(isolated_http + '/')
    if directory := os.getenv('SIDEBAR_LAYOUT_SCREENSHOTS'):
        expect(page.locator('.chat-welcome')).to_be_visible()
        page.screenshot(path=str(Path(directory) / 'sidebar-maximum-360.png'))
        handle.press('Home')
        page.locator('.chat-welcome h1').click()
        page.screenshot(path=str(Path(directory) / 'sidebar-minimum-240.png'))
        handle.press('End')
    page.set_viewport_size({'width': 760, 'height': 900})
    columns(0)
    expect(handle).to_be_hidden()
    page.set_viewport_size({'width': 390, 'height': 812})
    columns(0)
    page.get_by_role('button', name='打开导航', exact=True).click()
    expect(page.locator('.n-drawer').get_by_role('link', name='能力中心', exact=True)).to_be_visible()
    page.keyboard.press('Escape')
    page.set_viewport_size({'width': 1440, 'height': 900})
    columns(360)
