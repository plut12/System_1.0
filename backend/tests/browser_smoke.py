# 从浏览器验证登录、会话保存与恢复、文件操作、管理导航和移动端布局。
"""运行中的 Vite + FastAPI + 基础设施的浏览器验收。"""
import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = Path(os.environ.get('BROWSER_ARTIFACTS', str(ROOT / 'artifacts'))).resolve()
ARTIFACTS.mkdir(parents=True, exist_ok=True)
marker = "浏览器验收-" + uuid4().hex[:8]
errors = []


@contextmanager
def isolated_account():
    """烟测不再依赖管理员初始密码或当前工作台的默认模型配置。"""
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
    password = 'Smoke-' + uuid4().hex
    fixture = environment.__wrapped__(engine, password, hash_password(password))
    try:
        yield next(fixture).accounts['one_admin'], password
    finally:
        try:
            next(fixture)
        except StopIteration:
            pass
        engine.dispose()


with isolated_account() as (account, password), sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 960}, device_scale_factor=1)
    page = context.new_page()
    # 将冒烟验收的登录请求限定在测试账号对应的组织。
    def login_org(route):
        body = route.request.post_data_json
        body['org_slug'] = account.org_slug
        route.continue_(post_data=json.dumps(body))
    page.route('**/api/v1/auth/login', login_org)
    # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("http://127.0.0.1:15173")
    page.wait_for_load_state("networkidle")
    page.screenshot(path=str(ARTIFACTS / "login.png"), full_page=True)
    page.get_by_role("textbox", name="账号", exact=True).fill(account.username)
    page.get_by_role("textbox", name="密码", exact=True).fill(password)
    page.get_by_role("button", name="登录", exact=True).click()
    expect(page.get_by_role("heading", name="今天，有什么工作要处理？")).to_be_visible()
    page.wait_for_load_state("networkidle")
    page.screenshot(path=str(ARTIFACTS / "workspace.png"), full_page=True)
    # 会话保存、刷新恢复、重命名与归档。
    page.get_by_role("textbox", name="输入内容").fill(marker)
    page.get_by_role("button", name="保存到会话", exact=True).click()
    expect(page.locator(".message-body p")).to_have_text(marker)
    page.reload()
    page.wait_for_load_state("networkidle")
    expect(page.locator(".message-body p")).to_have_text(marker)
    page.get_by_role("button", name="重命名会话", exact=True).click()
    page.get_by_placeholder("会话标题").fill(marker + "-已重命名")
    page.get_by_role("button", name="保存", exact=True).click()
    expect(page.locator(".conversation-header h2")).to_have_text(marker + "-已重命名")
    page.get_by_role("button", name="归档会话", exact=True).click()
    page.get_by_role("button", name="归档", exact=True).click()
    expect(page.get_by_role("heading", name="今天，有什么工作要处理？")).to_be_visible()
    # 私有文件上传与下载，二进制内容核对后删除。
    page.get_by_role("link", name="文件空间", exact=True).first.click()
    expect(page.get_by_role('heading', name='文件空间', exact=True)).to_be_visible()
    page.wait_for_load_state('networkidle')
    payload = "海工文件浏览器验收".encode("utf-8")
    name = marker + ".txt"
    page.locator('input[type="file"]').set_input_files({"name": name, "mimeType": "text/plain", "buffer": payload})
    expect(page.get_by_text(name, exact=True)).to_be_visible()
    page.screenshot(path=str(ARTIFACTS / "files.png"), full_page=True)
    with page.expect_download() as info:
        page.get_by_role("button", name=f"下载 {name}", exact=True).click()
    assert Path(info.value.path()).read_bytes() == payload
    page.get_by_role("button", name=f"删除 {name}", exact=True).click()
    page.get_by_role("button", name="删除", exact=True).click()
    expect(page.get_by_text(name, exact=True)).to_have_count(0)
    # 页面以真实 API 数据渲染，检查全部管理路由。
    page.get_by_role("button", name="账号菜单", exact=True).click()
    page.get_by_role("menuitem", name="管理与运维", exact=True).click()
    for link, heading, screenshot in [
        ("成员管理", "成员管理", "users"), ("角色权限", "角色权限", "roles"),
        ("日志中心", "日志中心", "logs"), ("使用统计", "使用统计", "stats"), ("系统状态", "系统状态", "system"),
    ]:
        page.get_by_role("link", name=link, exact=True).click()
        expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        page.wait_for_load_state("networkidle")
        assert page.locator(".inline-error").count() == 0
        if screenshot == 'system':
            expect(page.get_by_role('heading', name='任务队列', exact=True)).to_be_visible()
            expect(page.get_by_role('heading', name='请求指标写入', exact=True)).to_be_visible()
        page.screenshot(path=str(ARTIFACTS / f"{screenshot}.png"), full_page=True)
    expect(page.get_by_text("基础服务连接正常", exact=True)).to_be_visible()
    # 390px 移动布局：可打开导航，主页面无横向溢出。
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("http://127.0.0.1:15173")
    page.wait_for_load_state("networkidle")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=str(ARTIFACTS / "mobile.png"), full_page=True)
    page.get_by_role("button", name="打开导航", exact=True).click()
    expect(page.get_by_role("dialog")).to_be_visible()
    assert not errors, errors
    browser.close()

report = {"result": "passed", "checks": ["login", "conversation_save", "refresh_restore", "rename", "archive", "file_upload", "file_download", "file_delete", "admin_routes", "dependency_health", "mobile_navigation", "no_horizontal_overflow", "no_page_errors"], "screenshots": str(ARTIFACTS)}
(ARTIFACTS / "browser-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report, ensure_ascii=True))
