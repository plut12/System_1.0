"""在两个独立 Chromium 上下文检查成员列表、管理表单冲突及模型参数。"""
import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


def run_round(browser, base_url, n, before, evidence):
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce")
    page = context.new_page()
    page.set_default_timeout(6000)
    issues = {key: {"round": n} for key in ("19", "20", "22")}
    preview = {"added_permissions": [], "removed_permissions": []}
    role = dict(id="member", code="member", name="普通成员", revision=1, permissions=[], member_count=1,
                is_builtin=False, can_edit=True, can_assign=True, can_delete=False,
                reasons={"assign": "", "edit": "", "delete": ""})
    user = dict(id="existing", user_id="existing", username="existing", display_name="初始成员",
                member_display_name="初始成员", authz_version=1, membership_status="active", can_edit=True,
                account_is_active=True, is_active=True, reason="", created_at="2026-11-24T00:00:00Z", roles=[role.copy()])
    roles = [role, {**role, "id": "field_team", "code": "field_team", "name": "已有自定义角色"}]
    users = [user]
    model_posts = []
    models = []
    errors = []
    user_reads = 0
    conflicts = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def intercept(route):
        nonlocal user_reads
        req = route.request
        path = urlsplit(req.url).path.removeprefix("/api/v1")
        method = req.method
        status_code = 200
        if path == "/auth/refresh":
            data = {"access_token": "qa-local"}
        elif path == "/auth/me":
            data = {"id": "qa", "membership_id": "qa", "display_name": "隔离验收", "username": "qa",
                    "org": {"id": "qa", "name": "测试组织"}, "is_system_admin": True, "authz_version": 1,
                    "permissions": ["roles:manage", "users:manage", "models:manage"]}
        elif path == "/admin/users" and method == "GET":
            user_reads += 1
            if user_reads == 1:
                status_code, data = 503, {"error": {"code": "UNAVAILABLE", "message": "模拟读取失败"}}
            else:
                query = parse_qs(urlsplit(req.url).query).get("q", [""])[0]
                rows = [u for u in users if query in u["username"] or query in u["display_name"]]
                data = {"items": rows, "total": len(rows), "page": 1, "page_size": 20}
        elif path == "/admin/roles" and method == "GET":
            data = {"items": roles}
        elif path in ("/admin/permissions", "/agents/executors"):
            data = {"items": []}
        elif path.endswith("/permissions"):
            data = {"permissions": []}
        elif path.endswith("/preview"):
            data = preview
        elif path in ("/admin/roles", "/admin/users") and method == "POST":
            payload = req.post_data_json
            is_role = path.endswith("/roles")
            key = "code" if is_role else "username"
            rows = roles if is_role else users
            if any(row[key] == payload[key] for row in rows):
                code = "ROLE_EXISTS" if is_role else "USERNAME_EXISTS"
                status_code, data = 409, {"error": {"code": code, "message": "该值已存在"}}
                conflicts.append(code)
            elif not is_role and payload["expected_role_revisions"][role["id"]] != role["revision"]:
                status_code, data = 409, {"error": {"code": "ROLE_VERSION_CONFLICT", "message": "角色已更新"}}
            else:
                row = (role if is_role else user).copy()
                row.update({k: v for k, v in payload.items() if k in row})
                row["id"] = payload[key]
                row["revision" if is_role else "authz_version"] = 1
                rows.append(row)
                status_code, data = 201, row
        elif method == "PATCH" and path.startswith(("/admin/users/", "/admin/roles/")):
            payload = req.post_data_json
            is_role = path.startswith("/admin/roles/")
            row = next(r for r in (roles if is_role else users) if r["id"] == path.rsplit("/", 1)[1])
            revision = "revision" if is_role else "authz_version"
            if payload["expected_" + revision] != row[revision]:
                code = "ROLE_VERSION_CONFLICT" if is_role else "AUTHZ_VERSION_CONFLICT"
                conflicts.append(code)
                status_code, data = 409, {"error": {"code": code, "message": "对象版本已更新"}}
            else:
                row[revision] += 1
                row.update({k: v for k, v in payload.items() if k in row})
                if not is_role:
                    row["member_display_name"] = row["display_name"]
                data = row
        elif path == "/model-configs" and method == "GET":
            data = {"items": models}
        elif path == "/model-configs" and method == "POST":
            payload = req.post_data_json
            model_posts.append(payload)
            row = dict(temperature=0.3, max_tokens=4096, context_window_tokens=32768, has_api_key=False)
            row.update(payload, id="model-" + str(len(models)))
            models.append(row)
            status_code, data = 201, row
        else:
            raise AssertionError((method, path))
        route.fulfill(status=status_code, json=data)

    page.route("**/api/v1/**", intercept)

    def capture(key, state):
        if evidence:
            page.screenshot(path=evidence / f"qa{key}-{state}-{n}.png")

    def button(parent, label):
        return parent.get_by_role("button", name=label, exact=True)

    page.goto(base_url + "/admin/users")
    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("模拟读取失败")
    empty = page.get_by_text("没有符合条件的成员", exact=True)
    zero = page.get_by_text("共 0 位成员", exact=True)
    if before:
        expect(empty).to_be_visible()
        expect(zero).to_be_visible()
    else:
        expect(alert).to_contain_text("成员列表加载失败")
        expect(empty).to_have_count(0)
        expect(zero).to_have_count(0)
        expect(page.locator(".count-badge")).to_have_count(0)
        capture("22", "error")
    issues["22"].update(error_visible=True, zero_footer_during_503=zero.count(),
                        empty_during_503=empty.count())
    button(alert, "重试").click()
    expect(page.get_by_text("共 1 位成员", exact=True)).to_be_visible()
    search = page.get_by_role("textbox", name="搜索成员")
    search.fill("QA-NOT-FOUND")
    button(page, "查询").click()
    expect(empty).to_be_visible()
    expect(zero).to_be_visible()
    issues["22"].update(retry_count=1, successful_zero_has_empty=True)
    search.fill("")
    button(page, "查询").click()
    expect(page.get_by_text("共 1 位成员", exact=True)).to_be_visible()

    for kind in ("user", "role"):
        is_role = kind == "role"
        if is_role:
            page.goto(base_url + "/admin/roles")
        modal = page.locator(".authorization-modal")
        identifier = modal.get_by_placeholder("document_manager，创建后不可修改" if is_role else "小写字母开头，至少 3 位")
        name = modal.get_by_placeholder("例如：项目资料员" if is_role else "仅在当前组织生效")
        confirm = button(modal, "确认保存角色" if is_role else "确认保存成员")
        check = button(modal, "预览变更")
        reload = button(modal, "重新加载最新数据并核对")
        button(page, "新建角色" if is_role else "添加成员").click()
        identifier.fill("field_team" if is_role else "existing")
        name.fill("巡检测试" + str(n))
        if not is_role:
            modal.get_by_placeholder("至少 12 位，请通过安全方式交付").fill("only-fixture-01")
        check.click()
        confirm.click()
        record = issues["20"][kind] = {}
        if before:
            expect(reload).to_be_visible()
            reload.click()
            expect(modal).to_be_visible()
            record.update(duplicate_reload_visible=True, duplicate_preview_remained=confirm.count() > 0)
            button(modal, "取消").click()
            continue
        expect(identifier).to_be_focused()
        expect(modal.get_by_text("角色编码已存在，请更换" if is_role else "账号已存在，请更换", exact=True)).to_be_visible()
        expect(reload).to_have_count(0)
        expect(confirm).to_have_count(0)
        capture("20", kind + "-duplicate")
        new_key = f"qa_{kind}_{n}"
        identifier.fill(new_key)
        check.click()
        if not is_role:
            role["revision"] += 1
            confirm.click()
            btn_label = "重新加载角色列表并核对"
            button(modal, btn_label).click()
            expect(identifier).to_have_value(new_key)
            expect(check).to_be_enabled()
            check.click()
            record["changed_assignment_role_reloaded_before_create"] = role["revision"]
        confirm.click()
        expect(modal).to_be_hidden()
        row = next(r for r in (roles if is_role else users) if r["id"] == new_key)
        panel = page.locator(".role-card" if is_role else "tbody tr").filter(has_text=new_key)
        button(panel, "编辑").click()
        name.fill("我的编辑")
        check.click()
        rev = "revision" if is_role else "authz_version"
        # 成功预览后，由另一编辑者将同一对象推进到 v2。
        row[rev] = 2
        row["name" if is_role else "display_name"] = "他人刚修改"
        if not is_role:
            row["member_display_name"] = row["display_name"]
        confirm.click()
        expect(reload).to_be_visible()
        reload.click()
        expect(name).to_have_value("他人刚修改")
        name.fill("复核后保存")
        check.click()
        confirm.click()
        expect(modal).to_be_hidden()
        assert row[rev] == 3
        record.update(duplicate_reload_visible=False, duplicate_field_focused=True,
                      stale_preview_removed=True, renamed_create_status=201,
                      reloaded_revision=2, saved_revision=row[rev])
    issues["20"]["business_errors"] = conflicts

    page.goto(base_url + "/models")
    button(page, "添加模型").first.click()
    modal = page.locator(".model-editor-modal")
    modal.get_by_role("textbox", name="显示名称").fill("配置验收 " + str(n))
    modal.get_by_role("textbox", name="模型名称").fill("fixture-model")
    def set_number(label, value):
        field = modal.get_by_label(label, exact=True)
        field.fill(value)
        field.press("Tab")
    def model_type(label):
        radio = modal.get_by_role("radio", name=label, exact=True)
        radio.press("Space")
        expect(radio).to_be_checked()
    set_number("Temperature", "")
    set_number("最大输出", "")
    set_number("上下文容量", "")
    model_type("嵌入模型")
    button(modal, "保存").click()
    if before:
        expect(page.get_by_text("请填写 Temperature 和最大输出", exact=True)).to_be_visible()
        expect(modal).to_be_visible()
        assert not model_posts
        issues["19"].update(embedding_save_requests=0, hidden_temperature_blocked=True)
    else:
        expect(modal).to_be_hidden()
        assert len(model_posts) == 1
        hidden = {"temperature", "max_tokens", "context_window_tokens"}
        assert not hidden.intersection(model_posts[0])
        issues["19"].update(embedding_save_requests=1, embedding_type=model_posts[0]["model_type"],
                            hidden_fields_sent=sorted(hidden.intersection(model_posts[0])))
        expect(page.get_by_text("配置验收 " + str(n), exact=True)).to_be_visible()
        capture("19", "saved")
        button(page, "添加模型").first.click()
        model_type("对话模型")
        modal.get_by_role("textbox", name="显示名称").fill("切换验证")
        modal.get_by_role("textbox", name="模型名称").fill("fixture-model")
        set_number("Temperature", "")
        set_number("最大输出", "")
        model_type("嵌入模型")
        model_type("对话模型")
        button(modal, "保存").click()
        expect(page.get_by_text("请填写 Temperature", exact=True)).to_be_visible()
        set_number("Temperature", "0.5")
        button(modal, "保存").click()
        expect(page.get_by_text("请填写最大输出", exact=True)).to_be_visible()
        model_type("重排序模型")
        button(modal, "保存").click()
        expect(modal).to_be_visible()
        assert len(model_posts) == 1
        modal.get_by_role("radio", name="API", exact=True).press("Space")
        modal.get_by_role("textbox", name="Base URL").fill("http://127.0.0.1:19998/v1")
        button(modal, "保存").click()
        expect(modal).to_be_hidden()
        assert len(model_posts) == 2 and model_posts[1]["model_type"] == "rerank"
        assert not hidden.intersection(model_posts[1])
        issues["19"].update(chat_missing_temperature_blocked=True, chat_missing_tokens_blocked=True,
                            ollama_rerank_missing_tokens_blocked=True, api_rerank_save_requests=1)
    assert not errors, errors
    context.close()
    return issues


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:15344")
    parser.add_argument("--before", action="store_true")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        rounds = [run_round(browser, args.base_url.rstrip("/"), n, args.before, args.evidence) for n in (1, 2)]
        browser.close()
    for key in rounds[0]:
        result = {"browser": browser.version, "environment": "isolated Chromium, controlled API",
                  "stage": "before" if args.before else "after", "rounds": [r[key] for r in rounds]}
        if args.evidence:
            artifact = args.evidence / f"qa{key}-{'before' if args.before else 'regression'}.json"
            artifact.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(key, result["stage"], len(result["rounds"]))
