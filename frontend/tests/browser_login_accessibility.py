"""在隔离浏览器中验证受保护链接的登录返回、字段反馈和密码显隐。"""
import argparse
import json
from pathlib import Path
from urllib.parse import quote, urlsplit

from playwright.sync_api import expect, sync_playwright


class LoginPage:
    def __init__(self, browser, base):
        self.base = base
        self.context = browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
        self.page = self.context.new_page()
        self.page.set_default_timeout(6500)
        self.posts = 0
        self.external = []
        self.authenticated = False
        self.expired = False
        self.page_errors = []
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.context.route("**/*", self.handle)
        self.user = self.page.locator('input[name="username"]')
        self.password = self.page.locator('input[name="password"]')
        self.submit = self.page.get_by_role("button", name="登录", exact=True)

    def handle(self, route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(self.base).netloc:
            self.external.append(url.netloc)
            return route.abort()
        if not url.path.startswith("/api/"):
            return route.continue_()
        path = url.path.removeprefix("/api/v1")
        if path == "/auth/login":
            self.posts += 1
            self.authenticated = True
            self.expired = False
            body = {"access_token": "fixture"}
        elif path == "/auth/logout":
            self.authenticated = False
            return route.fulfill(status=204)
        elif self.expired:
            return route.fulfill(status=401, json={"error": {"message": "测试会话已到期"}})
        elif path == "/auth/refresh":
            if not self.authenticated:
                return route.fulfill(status=401, json={"error": {"message": "请登录"}})
            body = {"access_token": "fixture"}
        elif path == "/auth/me":
            body = {"id": "qa", "membership_id": "member", "username": "fixture", "display_name": "现场测试",
                    "org": {"id": "org", "name": "测试组织"}, "permissions": ["files:read", "rag:read"],
                    "is_system_admin": False, "authz_version": 1}
        elif path == "/rag/options":
            body = {"available": True, "embedding_models": [], "rerank_models": []}
        elif path == "/conversations/options":
            body = {"models": [], "skills": [], "knowledge": {"available": False, "items": []}}
        else:
            body = {"items": [], "total": 0, "page": 1, "page_size": 20}
        return route.fulfill(json=body)

    def enter(self, target):
        self.page.goto(self.base + target)
        expect(self.submit).to_be_visible()
        self.page.wait_for_load_state("networkidle")

    def sign_in(self):
        self.user.fill("fixture")
        self.password.fill("fixture-password")
        self.submit.click()
        expect(self.page.locator(".app-shell")).to_be_visible()
        assert not self.external

    def location(self):
        return self.page.url.removeprefix(self.base)

    def close(self):
        self.context.close()
        assert not self.page_errors, self.page_errors


def navigation(browser, base, n, before):
    results = []
    cases = [(path, path) for path in ("/files", f"/knowledge?search=note-{n}&stage=all#directory")]
    if not before:
        for target in ("/admin/users", "/admin/agents-skills"):
            cases.append((target, "/"))
        for supplied in ("https://outside.invalid", "//outside.invalid", "/login", "/unknown-bookmark"):
            cases.append(("/login?redirect=" + quote(supplied, safe=""), "/"))
        cases.append(("/login", "/"))
    for target, destination in cases:
        ui = LoginPage(browser, base)
        ui.enter(target)
        login_url = ui.location()
        length_at_login = ui.page.evaluate("history.length")
        if not before and target.startswith("/knowledge"):
            ui.page.reload()
            expect(ui.submit).to_be_visible()
        ui.sign_in()
        expected = "/" if before else destination
        expect(ui.page).to_have_url(base + expected)
        length_after = ui.page.evaluate("history.length")
        assert ui.posts == 1 and length_after == length_at_login
        results.append({"target": target, "login_url": login_url, "returned": ui.location(),
                        "login_requests": ui.posts, "new_history_entries": length_after - length_at_login})
        ui.close()
    if not before:
        ui = LoginPage(browser, base)
        target = f"/files?view=round-{n}"
        ui.enter(target)
        ui.sign_in()
        expect(ui.page).to_have_url(base + target)
        ui.expired = True
        ui.page.get_by_role("button", name="搜索", exact=True).click()
        expect(ui.submit).to_be_visible()
        login_url = ui.location()
        ui.sign_in()
        expect(ui.page).to_have_url(base + target)
        results.append({"case": "expired_session", "target": target, "login_url": login_url,
                        "returned": ui.location(), "total_logins": ui.posts})
        ui.close()
    return {"round": n, "cases": results}


def validation(browser, base, n, before, evidence):
    ui = LoginPage(browser, base)
    ui.enter("/login")
    attempts = []
    for missing, values in (("both", ("", "")), ("password", ("fixture", "")), ("username", ("", "fixture-password"))):
        ui.user.fill(values[0])
        ui.password.fill(values[1])
        ui.submit.click()
        if before:
            expect(ui.page.get_by_text("请输入账号和密码", exact=True).first).to_be_visible()
        observed = []
        for field, value, name, message in ((ui.user, values[0], "username", "请输入账号"),
                                            (ui.password, values[1], "password", "请输入密码")):
            if not before and not value:
                expect(field).to_have_attribute("aria-invalid", "true")
                expect(field).to_have_accessible_description(message)
            invalid = field.get_attribute("aria-invalid") == "true"
            assert invalid == (not before and not value)
            observed.append({"field": name, "invalid": invalid, "describedby": field.get_attribute("aria-describedby")})
            if not before:
                assert field.evaluate("(e) => e.required || e.getAttribute('aria-required') === 'true'")
        focused = ui.page.evaluate("document.activeElement.name")
        if not before:
            assert focused == ("username" if not values[0] else "password")
            if missing == "both" and evidence:
                ui.page.screenshot(path=evidence / f"qa05-fields-{n}.png")
        attempts.append({"missing": missing, "focused": focused, "fields": observed})
        assert ui.posts == 0
    if not before:
        ui.user.fill("fixture")
        expect(ui.page.get_by_text("请输入账号", exact=True)).to_have_count(0)
        ui.submit.click()
        expect(ui.page.locator(".app-shell")).to_be_visible()
        assert ui.posts == 1
    result = {"round": n, "attempts": attempts, "posts_for_invalid_input": 0, "valid_posts": ui.posts}
    ui.close()
    return result


def visibility(browser, base, n, before, evidence):
    ui = LoginPage(browser, base)
    ui.enter("/login")
    ui.password.fill("test-secret")
    ui.password.press("Tab")
    focused = ui.page.evaluate("document.activeElement.getAttribute('aria-label') || document.activeElement.textContent.trim()")
    if before:
        expect(ui.submit).to_be_focused()
    else:
        show = ui.page.get_by_role("button", name="显示密码")
        hide = ui.page.get_by_role("button", name="隐藏密码")
        expect(show).to_be_focused()
        show.press("Enter")
        expect(hide).to_be_focused()
        expect(hide).to_have_attribute("aria-pressed", "true")
        expect(ui.password).to_have_attribute("type", "text")
        hide.press("Space")
        expect(show).to_have_attribute("aria-pressed", "false")
        expect(ui.password).to_have_attribute("type", "password")
        expect(ui.password).to_have_value("test-secret")
        if evidence:
            ui.page.screenshot(path=evidence / f"qa07-keyboard-{n}.png")
        show.press("Tab")
        expect(ui.submit).to_be_focused()
    assert ui.posts == 0
    result = {"round": n, "focus_after_password": focused, "enter_then_space": [] if before else ["text", "password"],
              "unexpected_login_requests": ui.posts, "final_input_type": ui.password.get_attribute("type")}
    ui.close()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:15173")
    parser.add_argument("--before", action="store_true")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for issue in (4, 5, 7):
            results = []
            for number in (1, 2):
                if issue == 4:
                    results.append(navigation(browser, args.base_url, number, args.before))
                elif issue == 5:
                    results.append(validation(browser, args.base_url, number, args.before, args.evidence))
                else:
                    results.append(visibility(browser, args.base_url, number, args.before, args.evidence))
            report = {"browser": browser.version, "mode": "isolated Chromium with controlled login API",
                      "stage": "before" if args.before else "fixed", "rounds": results}
            if args.evidence:
                (args.evidence / f"qa{issue:02d}-{report['stage']}.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"QA-{issue:02d} {report['stage']} two rounds passed", flush=True)
        browser.close()
