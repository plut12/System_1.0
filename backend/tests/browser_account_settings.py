"""账号菜单验收；使用隔离组织及临时账号，不依赖真实管理员的密码。"""
import json
from pathlib import Path
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment as isolated_environment

settings = get_settings()
artifacts = Path(__file__).resolve().parents[2] / "artifacts"
artifacts.mkdir(exist_ok=True)
marker = uuid4().hex[:10]
username = ""
password = "Initial-" + uuid4().hex
replacement = "Changed-" + uuid4().hex
model_label = "设置验收-" + marker
synthetic_key = "sk-browser-test-" + marker
api = httpx.Client(base_url="http://127.0.0.1:18000/api/v1", trust_env=False,
                   headers={"Origin": "http://127.0.0.1:15173"}, timeout=15)
engine = fixture = None
errors = []
report_path = artifacts / "account-settings-report.json"
report_path.write_text(json.dumps({"mode": "real_api_isolated_org", "result": "running"}), encoding="utf-8")


# 用本用例账号完成认证并建立页面或 API 状态，不复用其他测试的登录会话。
def login(page, value):
    page.get_by_role("textbox", name="账号", exact=True).fill(username)
    page.get_by_role("textbox", name="密码", exact=True).fill(value)
    page.get_by_role("button", name="登录", exact=True).click()


# 打开目标菜单并返回可定位的浮层，调用方继续断言实际交互。
def menu(page, item):
    page.get_by_role("button", name="账号菜单", exact=True).click()
    page.get_by_role("menuitem", name=item, exact=True).click()


# 在目标弹窗可见后保存布局证据，不使用截图代替功能断言。
def modal_screenshot(page, filename, mobile=False):
    page.wait_for_load_state("networkidle")
    if mobile:
        page.locator(".n-drawer").wait_for(state="hidden")
    expect(page.locator(".n-message")).to_have_count(0, timeout=10000)
    page.locator(".n-modal").evaluate("element => Promise.all(element.getAnimations({subtree: true}).map(animation => animation.finished.catch(() => {})))")
    page.screenshot(path=str(artifacts / filename), full_page=True)


try:
    engine = create_engine(settings.migration_database_url, hide_parameters=True, connect_args={"connect_timeout": 5})
    fixture = isolated_environment.__wrapped__(engine, password, hash_password(password))
    test_environment = next(fixture)
    account = test_environment.accounts["one_admin"]
    username = account.username
    old_login = api.post("/auth/login", json={"username": username, "password": password, "org_slug": account.org_slug})
    old_login.raise_for_status()
    stale_token = old_login.json()["access_token"]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 960})
        page = context.new_page()
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on("pageerror", lambda error: errors.append(str(error)))
        # 在测试登录请求中注入本用例组织，避免落入默认工作台组织。
        def login_org(route):
            data = route.request.post_data_json
            data["org_slug"] = account.org_slug
            route.continue_(post_data=json.dumps(data))
        page.route("**/api/v1/auth/login", login_org)
        try:
            page.goto("http://127.0.0.1:15173")
            page.wait_for_load_state("networkidle")
            login(page, password)
            expect(page.get_by_role("heading", name="今天，有什么工作要处理？")).to_be_visible()
            trigger = page.get_by_role("button", name="账号菜单", exact=True)
            trigger.click()
            expect(page.get_by_role("menu", name="账号设置")).to_be_visible()
            expect(trigger).to_have_attribute("aria-expanded", "true")
            for label in ("权限设置", "管理与运维", "模型配置", "记忆管理", "修改密码", "退出登录"):
                expect(page.get_by_role("menuitem", name=label, exact=True)).to_have_count(1)
            page.wait_for_load_state("networkidle")
            page.evaluate("() => Promise.all(document.getAnimations().filter(animation => animation.effect?.getComputedTiming().iterations !== Infinity).map(animation => animation.finished.catch(() => {})))")
            expect(page.get_by_role("menu", name="账号设置")).to_be_visible()
            page.screenshot(path=str(artifacts / "account-menu.png"), full_page=True)
            page.keyboard.press("Escape")
            expect(trigger).to_have_attribute("aria-expanded", "false")
            # 真正的模型配置保存、重新打开、密钥不回显、编辑与删除。
            menu(page, "模型配置")
            page.wait_for_load_state("networkidle")
            expect(page.get_by_role("heading", name="模型库", exact=True)).to_be_visible()
            page.get_by_role("button", name="添加模型", exact=True).first.click()
            page.get_by_role("radio", name="API", exact=True).check()
            page.get_by_role("textbox", name="显示名称", exact=True).fill(model_label)
            page.get_by_role("textbox", name="Base URL", exact=True).fill("http://127.0.0.1:8000/v1")
            page.get_by_role("textbox", name="模型名称", exact=True).fill("test-chat")
            page.get_by_role("textbox", name="API Key", exact=True).fill(synthetic_key)
            # 新配置默认不选为默认模型，保留工作空间中用户自己的设置。
            page.get_by_role("button", name="保存", exact=True).click()
            expect(page.get_by_text("模型配置已保存", exact=True)).to_be_visible()
            card = page.get_by_role("article", name=model_label, exact=True)
            card.get_by_role("button", name="编辑", exact=True).click()
            expect(page.get_by_role("textbox", name="API Key", exact=True)).to_have_value("")
            expect(page.get_by_text("密钥已配置，不会回显", exact=True)).to_be_visible()
            page.get_by_role("button", name="取消", exact=True).click()
            page.locator(".brand").click()
            menu(page, "模型配置")
            card.get_by_role("button", name="编辑", exact=True).click()
            expect(page.get_by_role("textbox", name="模型名称", exact=True)).to_have_value("test-chat")
            expect(page.get_by_role("textbox", name="API Key", exact=True)).to_have_value("")
            page.get_by_role("textbox", name="模型名称", exact=True).fill("test-chat-updated")
            page.get_by_role("button", name="保存", exact=True).click()
            page.wait_for_load_state("networkidle")
            card.get_by_role("button", name="编辑", exact=True).click()
            expect(page.get_by_role("textbox", name="模型名称", exact=True)).to_have_value("test-chat-updated")
            expect(page.get_by_text("密钥已配置，不会回显", exact=True)).to_be_visible()
            modal_screenshot(page, "model-config-dialog.png")
            page.get_by_role("button", name="取消", exact=True).click()
            card.get_by_role("button", name=f"{model_label}的更多操作", exact=True).click()
            page.get_by_text("删除模型", exact=True).click()
            page.locator(".n-dialog").get_by_role("button", name="删除", exact=True).click()
            expect(card).to_have_count(0)
            # 先确认校验失败不会关闭弹窗，再真正修改临时账号密码。
            menu(page, "修改密码")
            modal_screenshot(page, "change-password-dialog.png")
            page.get_by_role("textbox", name="当前密码", exact=True).fill("wrong-password")
            page.get_by_role("textbox", name="新密码", exact=True).fill(replacement)
            page.get_by_role("textbox", name="确认新密码", exact=True).fill(replacement)
            page.get_by_role("button", name="确认修改", exact=True).click()
            expect(page.get_by_text("当前密码不正确", exact=True)).to_be_visible()
            page.get_by_role("textbox", name="当前密码", exact=True).fill(password)
            page.get_by_role("textbox", name="确认新密码", exact=True).fill(replacement + "mismatch")
            page.get_by_role("button", name="确认修改", exact=True).click()
            expect(page.get_by_text("两次输入的新密码不一致", exact=True)).to_be_visible()
            page.get_by_role("textbox", name="确认新密码", exact=True).fill(replacement)
            page.get_by_role("button", name="确认修改", exact=True).click()
            expect(page.get_by_role("button", name="登录", exact=True)).to_be_visible()
            revoked = api.get("/auth/me", headers={"Authorization": "Bearer " + stale_token})
            assert revoked.status_code == 401
            login(page, password)
            expect(page.get_by_text("账号或密码错误", exact=True)).to_be_visible()
            login(page, replacement)
            expect(page.get_by_role("heading", name="今天，有什么工作要处理？")).to_be_visible()
            # 390px 移动入口与两个弹窗。
            page.set_viewport_size({"width": 390, "height": 844})
            page.get_by_role("button", name="打开导航", exact=True).click()
            menu(page, "权限设置")
            expect(page.locator(".n-drawer")).to_be_hidden()
            expect(page.get_by_role("radio", name="仅当前会话")).to_be_checked()
            page.keyboard.press("Escape")
            expect(page.get_by_role("button", name="保存设置")).to_be_hidden()
            page.get_by_role("button", name="打开导航", exact=True).click()
            menu(page, "修改密码")
            expect(page.get_by_role("textbox", name="当前密码", exact=True)).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            modal_screenshot(page, "account-mobile-password.png", mobile=True)
            page.get_by_role("button", name="取消", exact=True).click()
            page.get_by_role("button", name="打开导航", exact=True).click()
            menu(page, "模型配置")
            expect(page.get_by_role("heading", name="模型库", exact=True)).to_be_visible()
            page.get_by_role("button", name="添加模型", exact=True).first.click()
            expect(page.get_by_role("textbox", name="显示名称", exact=True)).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            modal_screenshot(page, "account-mobile-model.png", mobile=True)
            save_button = page.get_by_role("button", name="保存", exact=True)
            save_button.scroll_into_view_if_needed()
            expect(save_button).to_be_in_viewport()
            page.get_by_role("button", name="取消", exact=True).click()
            page.set_viewport_size({"width": 1440, "height": 960})
            menu(page, "退出登录")
            expect(page.get_by_role("button", name="登录", exact=True)).to_be_visible()
            assert not errors, errors
        finally:
            browser.close()
except Exception:
    report_path.write_text(json.dumps({"mode": "real_api_isolated_org", "result": "failed"}), encoding="utf-8")
    raise
finally:
    api.close()
    try:
        if fixture:
            try:
                next(fixture)
            except StopIteration:
                pass
    finally:
        if engine:
            engine.dispose()

report = {"mode": "real_api_isolated_org", "result": "passed", "checks": ["account_menu", "escape_to_close", "model_create", "model_reload", "model_key_not_echoed", "model_update", "model_delete", "password_wrong_current", "password_confirmation", "password_change", "old_session_revoked", "old_password_rejected", "new_password_login", "mobile_password_dialog", "mobile_model_dialog", "no_horizontal_overflow", "logout", "no_page_errors"]}
report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report, ensure_ascii=True))
