"""验证角色编辑器保存、关闭及迟到回调。每轮使用独立浏览器上下文和内存角色目录。"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def role(code, name):
    return {"id": code, "code": code, "name": name, "permissions": [], "revision": 1,
            "is_builtin": False, "member_count": 0, "can_edit": True, "can_assign": True,
            "can_delete": True, "reasons": {"edit": "", "assign": "", "delete": ""}}


def verify(browser, base_url, round_number, evidence):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    page = context.new_page()
    first_code, other_code = f"qa_create_{round_number}", f"qa_edit_{round_number}"
    roles = {other_code: role(other_code, f"第二个角色 {round_number}")}
    saves, errors, unexpected = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def intercept(route):
        req = route.request
        path = urlsplit(req.url).path.removeprefix("/api/v1")
        if path == "/auth/refresh":
            data = {"access_token": "qa"}
        elif path == "/auth/me":
            data = {"id": "qa", "membership_id": "qa", "display_name": "隔离验收", "username": "qa",
                    "org": {"id": "qa", "name": "验收组织"}, "is_system_admin": True,
                    "authz_version": 1, "permissions": ["roles:manage", "users:manage"]}
        elif path == "/admin/permissions":
            data = {"items": [{"code": "files:read", "name": "查看文件", "module": "文件",
                               "can_grant": True, "reason": "", "hint": ""}]}
        elif path == "/admin/roles" and req.method == "GET":
            data = {"items": list(roles.values())}
        elif path in ("/admin/users", "/agents/executors"):
            data = {"items": [], "total": 0, "page": 1, "page_size": 20}
        elif path.endswith("/preview"):
            data = {"added_permissions": [], "removed_permissions": [], "revision": 1}
        elif path.startswith("/admin/roles") and req.method in ("POST", "PATCH"):
            saves.append(route)
            return
        else:
            unexpected.append([req.method, path])
            route.abort()
            return
        route.fulfill(json=data)

    page.route("**/api/v1/**", intercept)
    page.goto(base_url.rstrip("/") + "/admin/users")
    page.wait_for_load_state("networkidle")
    page.get_by_role("link", name="角色权限", exact=True).click()
    editor = page.locator(".authorization-modal")
    name = editor.get_by_placeholder("例如：项目资料员")
    code = editor.get_by_placeholder("document_manager，创建后不可修改")
    cancel = editor.get_by_role("button", name="取消", exact=True)
    preview = editor.get_by_role("button", name="预览变更", exact=True)
    confirm = editor.get_by_role("button", name="确认保存角色")
    close = editor.locator(".n-card-header__close")
    new_role = page.get_by_role("button", name="新建角色", exact=True)

    def submit():
        with page.expect_request(lambda r: r.method in ("POST", "PATCH") and "/admin/roles" in r.url
                                 and not urlsplit(r.url).path.endswith("/preview")):
            confirm.click()
        return saves[-1]

    def physical_click(box):
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)

    def snapshot(label):
        if evidence:
            page.screenshot(path=evidence / f"qa23-{label}-{round_number}.png")

    first_name = f"巡检角色 {round_number}"
    new_role.click()
    name.fill(first_name)
    code.fill(first_code)
    preview.click()
    expect(confirm).to_be_visible()
    close_box = close.bounding_box()
    held = submit()
    expect(close).to_have_count(0)
    expect(cancel).to_be_disabled()
    expect(confirm).to_be_disabled()
    expect(name).to_be_disabled()
    expect(code).to_be_disabled()
    expect(editor.get_by_role("button", name="项目资料员")).to_be_disabled()
    checks = {}
    for label, action in [("Esc", lambda: page.keyboard.press("Escape")),
                          ("遮罩", lambda: page.mouse.click(5, 5)),
                          ("右上角原关闭位置", lambda: physical_click(close_box)),
                          ("取消", lambda: physical_click(cancel.bounding_box())),
                          ("重复确认", lambda: physical_click(confirm.bounding_box()))]:
        action()
        expect(editor).to_be_visible()
        expect(name).to_have_value(first_name)
        expect(code).to_have_value(first_code)
        assert len(saves) == 1
        checks[label] = {"name": name.input_value(), "code": code.input_value(), "requests": len(saves)}
    snapshot("saving")

    held.fulfill(status=503, json={"error": {"message": "角色服务暂不可用，请重试"}})
    expect(editor.get_by_role("alert")).to_have_text("角色服务暂不可用，请重试")
    expect(confirm).to_be_enabled()
    expect(cancel).to_be_enabled()
    expect(close).to_be_visible()
    expect(name).to_have_value(first_name)
    expect(code).to_have_value(first_code)
    retry = submit()
    assert held.request.post_data_json == retry.request.post_data_json
    roles[first_code] = role(first_code, first_name)

    # 创建成功后仍有身份刷新在途；新开的编辑表单须可保存且不受旧刷新失败影响。
    profile = []
    page.route("**/api/v1/auth/me", lambda route: profile.append(route), times=1)
    with page.expect_request("**/api/v1/auth/me"):
        retry.fulfill(status=201, json=roles[first_code])
    expect(editor).to_be_hidden()
    page.locator(".role-card").filter(has_text=other_code).get_by_role("button", name="编辑").click()
    second_name = f"修改中的角色 {round_number}"
    name.fill(second_name)
    preview.click()
    edit = submit()
    assert edit.request.method == "PATCH" and urlsplit(edit.request.url).path.endswith("/" + other_code)
    assert edit.request.post_data_json["expected_revision"] == 1
    profile[0].fulfill(status=503, json={"error": {"message": "身份刷新暂不可用"}})
    expect(page.get_by_text("角色已保存，当前权限刷新失败：身份刷新暂不可用")).to_be_visible()
    expect(editor.get_by_role("alert")).to_have_count(0)
    expect(name).to_have_value(second_name)
    expect(confirm).to_be_disabled()
    # 成功保存后的列表刷新独立于新草稿。
    expect(page.locator(".role-card").filter(has_text=first_code)).to_contain_text(first_name)

    # 浏览器后退、前进可重新进入角色页。旧页面提交返回时，新页面的草稿不得被关闭。
    page.go_back()
    expect(page).to_have_url(base_url.rstrip("/") + "/admin/users")
    expect(editor).to_be_hidden()
    page.go_forward()
    expect(page).to_have_url(base_url.rstrip("/") + "/admin/roles")
    new_role.click()
    third_name, third_code = f"保留的新草稿 {round_number}", f"qa_draft_{round_number}"
    name.fill(third_name)
    code.fill(third_code)
    roles[other_code].update(name=second_name, revision=2)
    with page.expect_response(lambda response: response.request.method == "PATCH" and other_code in response.url):
        edit.fulfill(json=roles[other_code])
    page.wait_for_load_state("networkidle")
    expect(editor).to_be_visible()
    expect(name).to_have_value(third_name)
    expect(code).to_have_value(third_code)
    expect(editor.get_by_role("alert")).to_have_count(0)
    expect(cancel).to_be_enabled()
    expect(preview).to_be_enabled()
    snapshot("late-response")
    cancel.click()
    expect(editor).to_be_hidden()
    assert not errors and not unexpected, (errors, unexpected)
    assert len(saves) == 3
    record = {"round": round_number, "while_save_pending": checks,
              "503_retry_same_body": held.request.post_data_json == retry.request.post_data_json,
              "role_after_retry": roles[first_code]["name"], "new_save_guarded_during_old_refresh": True,
              "new_draft_after_old_patch": {"name": third_name, "code": third_code},
              "writes": [{"method": r.request.method, "path": urlsplit(r.request.url).path,
                          "role_code": r.request.post_data_json["code"]} for r in saves],
              "page_errors": errors, "unhandled_api_requests": unexpected}
    context.close()
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:15173")
    parser.add_argument("--evidence-dir", type=Path)
    args = parser.parse_args()
    if args.evidence_dir:
        args.evidence_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        report = {"environment": "Chromium, isolated browser contexts, synthetic browser-routed API",
                  "route": "/admin/roles", "browser": chromium.version,
                  "rounds": [verify(chromium, args.base_url, n, args.evidence_dir) for n in (1, 2)]}
        chromium.close()
    if args.evidence_dir:
        (args.evidence_dir / "qa23-role-save.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("PASS two independent role-save browser rounds")
