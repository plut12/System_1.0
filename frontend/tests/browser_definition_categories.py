"""在指定本地前端上验证定义分类、迟到请求与编辑器。全部 API 均在浏览器内受控。"""
import argparse
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def definition(kind):
    return {
        "id": kind, "key": kind, "name": "示例专家" if kind == "agents" else "示例技能",
        "description": "", "instructions": "", "version": 1, "is_enabled": False,
        "is_visible": True, "is_builtin": False, "stage": "custom",
        "updated_at": "2026-11-24T00:00:00Z",
    }


def list_result(kind):
    return {"items": [definition(kind)], "total": 1, "page": 1, "page_size": 20}


def verify(base_url):
    pending = []
    unexpected = []

    def api(route):
        path = urlsplit(route.request.url).path.removeprefix("/api/v1")
        if path == "/auth/refresh":
            data = {"access_token": "qa"}
        elif path == "/auth/me":
            data = {"id": "qa", "membership_id": "qa", "display_name": "QA", "username": "qa",
                    "org": {"id": "qa", "name": "QA"}, "authz_version": 1, "is_system_admin": True,
                    "permissions": ["agents:manage", "skills:manage"]}
        elif path == "/agents/executors":
            data = {"items": []}
        elif path in ("/admin/agents", "/admin/skills"):
            data = list_result(path.split("/")[-1])
        else:
            unexpected.append((route.request.method, path))
            route.abort()
            return
        route.fulfill(json=data)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(reduced_motion="reduce")
        page.route("**/api/v1/**", api)
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        path = base_url.rstrip("/") + "/admin/agents-skills"
        page.goto(path)
        rows = page.locator(".definition-table tbody tr")
        tab = page.locator(".definition-tabs")
        editor = page.locator(".definition-editor")
        alert = page.locator(".definition-management > [role=alert]")

        def hold_request(pattern, trigger):
            page.route(pattern, lambda route: pending.append(route), times=1)
            with page.expect_request(pattern):
                trigger()
            assert len(pending) == 1
            return pending.pop()

        def expect_list(kind):
            expect(rows).to_have_count(1)
            expect(rows).to_contain_text(definition(kind)["name"])

        def select(kind):
            tab.get_by_role("button", name="智能体" if kind == "agents" else "Skill", exact=True).click()

        for old, new in [("agents", "skills"), ("skills", "agents")]:
            expect_list(old)
            delayed = hold_request(f"**/admin/{new}?**", lambda: select(new))
            expect(rows).to_have_count(0)
            expect(page.locator(".definition-pagination")).to_be_hidden()
            delayed.fulfill(status=503, json={"error": {"message": "分类服务暂不可用"}})
            expect(alert).to_contain_text("分类服务暂不可用")
            expect(rows).to_have_count(0)
            expect(page.locator(".definition-empty")).to_be_hidden()
            alert.get_by_role("button", name="重试").click()
            expect_list(new)

            # 等旧分类响应返回时，新分类已经完成读取。
            late = hold_request(f"**/admin/{old}?**", lambda: select(old))
            select(new)
            expect_list(new)
            late.fulfill(json=list_result(old))
            page.wait_for_load_state("networkidle")
            expect_list(new)
            expect(alert).to_be_hidden()

        old_toggle = hold_request("**/admin/agents/agents",
                                  lambda: rows.get_by_role("switch", name="启用智能体 示例专家").click())
        assert old_toggle.request.post_data_json["is_enabled"] is True
        select("skills")
        expect_list("skills")
        old_toggle.fulfill(status=503, json={"error": {"message": "旧分类开关失败"}})
        page.wait_for_load_state("networkidle")
        expect(page.get_by_text("旧分类开关失败", exact=True)).to_have_count(0)
        expect(rows.get_by_role("switch", name="启用Skill 示例技能")).to_be_enabled()

        # 先从带 Skill 查询的地址进入普通管理链接，再用浏览器后退切换分类。
        page.goto(path + "?tab=skills")
        expect_list("skills")
        page.get_by_role("link", name="专家与技能管理", exact=True).click()
        expect_list("agents")
        old_choices = hold_request("**/admin/skills?*page_size=100*",
                                   lambda: rows.get_by_role("button", name="编辑 示例专家").click())
        old_save = hold_request("**/admin/agents/agents",
                                lambda: editor.get_by_role("button", name="保存定义").click())
        assert old_save.request.method == "PATCH"
        page.go_back()
        expect_list("skills")
        expect(editor).to_be_hidden()
        rows.get_by_role("button", name="编辑 示例技能").click()
        expect(editor.get_by_label("定义名称")).to_have_value("示例技能")
        old_choices.fulfill(status=503, json={"error": {"message": "旧专家草稿的请求失败"}})
        old_save.fulfill(json=definition("agents"))
        page.wait_for_load_state("networkidle")
        expect(editor).to_be_visible()
        expect(editor.get_by_label("定义名称")).to_have_value("示例技能")
        expect(editor.get_by_role("alert")).to_have_count(0)
        expect(editor.get_by_role("button", name="保存定义")).to_be_enabled()
        assert not page_errors, page_errors
        assert not unexpected, unexpected
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:15173")
    verify(parser.parse_args().base_url)
    print("PASS definition category loading, 503, retry, stale response and editor isolation")
