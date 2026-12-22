"""在隔离 Chromium 验证成员字段的可访问名称、逐项校验和记忆正文错误恢复。"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


LABELS = ["账号", "组织内显示名", "初始密码", "角色"]
MEMORY_ERROR = "请输入记忆内容，不能仅为空格"


def check(browser, base_url, number, baseline, evidence):
    users, memories, writes, errors = [], [], [], []
    role = dict(id="qa-role", code="qa", name="巡检员", revision=1, permissions=[], can_assign=True, reasons={})
    extra_role = {**role, "id": "qa-reporter", "code": "reporter", "name": "记录员"}
    catalog = [role, extra_role] + [
        {**role, "id": f"qa-task-{i}", "code": f"qa{i}", "name": f"测试角色 {i}"} for i in range(3, 22)
    ]
    context = browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
    page = context.new_page()
    page.set_default_timeout(5000)
    page.on("pageerror", lambda e: errors.append(str(e)))

    def api(route):
        req = route.request
        path = urlsplit(req.url).path.removeprefix("/api/v1")
        if path == "/auth/refresh":
            data = {"access_token": "qa-fixture"}
        elif path == "/auth/me":
            data = {"id": "admin", "membership_id": "m", "username": "qa", "display_name": "测试管理员",
                    "org": {"id": "isolated", "name": "测试组织"}, "is_system_admin": True,
                    "authz_version": 1, "permissions": ["users:manage", "memory:manage_self"]}
        elif path == "/admin/roles":
            data = {"items": catalog}
        elif path == "/admin/users" and req.method == "POST":
            body = req.post_data_json
            assert len(set(body["role_ids"])) == 20 and len(body["password"]) == 12
            data = dict(id="created", display_name=body["display_name"], username=body["username"],
                        roles=[r for r in catalog if r["id"] in body["role_ids"]], can_edit=True, account_is_active=True, membership_status="active",
                        is_active=True, created_at="2026-11-24T00:00:00Z")
            writes.append("member")
            users.append(data)
        elif path == "/admin/users":
            data = {"items": users, "total": len(users), "page": 1, "page_size": 20}
        elif path == "/memories" and req.method == "POST":
            data = {**req.post_data_json, "id": "memory", "status": "active", "sources": [],
                    "content_version": 1, "updated_at": "2026-11-24T00:00:00Z"}
            memories.append(data)
            writes.append("memory")
        elif path == "/memories":
            data = {"items": memories, "total": len(memories), "page": 1, "page_size": 20}
        elif path == "/memory/preferences":
            data = {"read_enabled": False, "collect_enabled": False}
        else:
            data = {"items": [], "total": 0}
        route.fulfill(status=201 if path in ("/memories", "/admin/users") and req.method == "POST" else 200,
                      json=data)

    context.route("**/api/v1/**", api)
    page.goto(base_url + "/admin/users", wait_until="networkidle")
    page.get_by_role("button", name="添加成员", exact=True).click()
    member = page.locator(".authorization-modal")
    preview = member.get_by_role("button", name="预览变更")
    fields = member.get_by_role("textbox", name="账号", exact=True)
    expected_controls = [
        fields, member.get_by_role("textbox", name=LABELS[1], exact=True),
        member.get_by_label(LABELS[2], exact=True),
        member.get_by_role("combobox", name=LABELS[3], exact=True),
    ]
    preview.click()
    marks = member.locator(".n-form-item-label__asterisk").count()
    labels = [field.count() for field in expected_controls]
    with_required = member.locator("[required], [aria-required=true]").count()
    member_result = {"round": number, "label_matches": labels, "native_required_fields": with_required,
                     "visible_required_marks": marks}
    if baseline:
        expect(member.get_by_role("alert")).to_contain_text("请填写组织内显示名")
        assert labels == [0, 0, 0, 0] and with_required == marks == 0
    else:
        assert labels == [1, 1, 1, 1] and with_required == marks == 4
        for control in expected_controls:
            expect(control).to_have_attribute("aria-invalid", "true")
            desc = control.get_attribute("aria-describedby")
            expect(member.locator("#" + desc)).to_be_visible()
        if evidence:
            member.screenshot(path=evidence / f"qa21-fields-{number}.png")
        focus_steps = []
        for control, value, label in zip(expected_controls, [f"inspector{number}", f"轮班员 {number}", "😀" * 12], LABELS):
            expect(control).to_be_focused()
            focus_steps.append(label)
            if label == "初始密码":
                for length, error in [(6, "初始密码至少需要 12 位"), (129, "初始密码最多允许 128 位")]:
                    control.fill("😀" * length)
                    preview.click()
                    expect(control).to_be_focused()
                    expect(member.locator("#" + control.get_attribute("aria-describedby"))).to_have_text(error)
                control.fill("😀" * 128)
                expect(control).not_to_have_attribute("aria-invalid", "true")
            control.fill(value)
            expect(control).not_to_have_attribute("aria-invalid", "true")
            preview.click()
        roles = expected_controls[-1]
        expect(roles).to_be_focused()
        assert roles.get_attribute("tabindex") == "0"
        focus_steps.append(LABELS[-1])
        roles.press("ArrowDown")
        panel = page.get_by_role("listbox", name="角色", exact=True)
        expect(panel).to_be_visible()
        roles.press("ArrowDown")
        active_id = roles.get_attribute("aria-activedescendant")
        assert active_id and page.locator("#" + active_id).get_attribute("role") == "option"
        roles.press("Enter")
        expect(roles).not_to_have_attribute("aria-invalid", "true")
        for role_name in ("巡检员", "记录员"):
            option = panel.get_by_role("option", name=role_name, exact=True)
            if option.get_attribute("aria-selected") == "false":
                option.click()
            expect(option).to_have_attribute("aria-selected", "true")
        panel.get_by_role("option", name="记录员").click()
        expect(panel.get_by_role("option", name="记录员")).to_have_attribute("aria-selected", "false")
        expect(panel.get_by_role("option", name="巡检员")).to_have_attribute("aria-selected", "true")
        # 将虚拟列表中可视区外的选项滚到屏幕上，再通过鼠标逐项选择。
        scroll = panel.locator(".n-virtual-list")
        for index, item in enumerate(catalog[1:], start=1):
            scroll.evaluate("(el, position) => { el.scrollTop = el.scrollHeight * position - el.clientHeight / 2 }",
                            index / len(catalog))
            option = panel.get_by_role("option", name=item["name"], exact=True)
            expect(option).to_have_attribute("aria-selected", "false")
            option.click()
            expect(option).to_have_attribute("aria-selected", "true")
        expect(member.locator("#member-roles-error")).to_have_text("最多可选择 20 个角色")
        roles.press("Escape")
        preview.click()
        expect(roles).to_be_focused()
        expect(member.get_by_role("button", name="确认保存成员")).to_have_count(0)
        assert not writes
        roles.click()
        panel.get_by_role("option", selected=True).first.click()
        expect(roles).not_to_have_attribute("aria-invalid", "true")
        roles.press("Escape")
        expect(panel).to_be_hidden()
        preview.click()
        member.get_by_role("button", name="确认保存成员").click()
        expect(member).to_be_hidden()
        page.reload(wait_until="networkidle")
        expect(page.get_by_role("row").filter(has_text=f"inspector{number}")).to_contain_text(f"轮班员 {number}")
        assert writes == ["member"]
        member_result.update(focus_steps=focus_steps, saved_user=users[0]["username"], save_requests=1,
                             multi_select_toggled_without_modifiers=True, keyboard_active_option=active_id,
                             rejected_password_code_points=[6, 129], accepted_password_code_points=[12, 128],
                             rejected_role_count=21, saved_role_count=len(users[0]["roles"]))

    page.goto(base_url + "/memory", wait_until="networkidle")
    page.get_by_role("button", name="添加记忆").click()
    editor = page.locator(".memory-editor")
    content = editor.get_by_role("textbox", name="记忆内容")
    save = editor.get_by_role("button", name="确认保存")
    samples = []
    for value in ("", "   "):
        content.fill(value)
        save.click()
        message = editor.get_by_text(MEMORY_ERROR, exact=True)
        if baseline:
            expect(message).to_have_count(0)
        else:
            expect(message).to_be_visible()
            expect(content).to_be_focused()
            expect(content).to_have_attribute("aria-invalid", "true")
            assert message.get_attribute("id") == content.get_attribute("aria-describedby")
        assert writes.count("memory") == 0
        samples.append(dict(input_length=len(value), inline_message=message.count(), focused=content.evaluate(
            "(el) => document.activeElement === el"), invalid=content.get_attribute("aria-invalid"), requests=0))
    memory_result = {"round": number, "invalid_inputs": samples}
    if not baseline:
        if evidence:
            editor.screenshot(path=evidence / f"qa15-error-{number}.png")
        text = f"轮班习惯 {number}"
        content.fill(text)
        expect(editor.get_by_text(MEMORY_ERROR, exact=True)).to_have_count(0)
        expect(content).not_to_have_attribute("aria-invalid", "true")
        save.click()
        expect(editor).to_be_hidden()
        page.reload(wait_until="networkidle")
        expect(page.locator(".memory-card")).to_contain_text(text)
        assert writes.count("memory") == 1
        memory_result.update(saved_text=text, save_requests=1, refreshed=True)
    assert not errors, errors
    context.close()
    return {21: member_result, 15: memory_result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        runs = [check(browser, args.base_url.rstrip("/"), n, args.baseline, args.evidence) for n in (1, 2)]
        for issue in (21, 15):
            report = dict(mode="isolated Chromium, controlled API", browser=browser.version,
                          rounds=[r[issue] for r in runs])
            if args.evidence:
                stage = "before" if args.baseline else "fixed"
                (args.evidence / f"qa{issue}-{stage}.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"QA-{issue}: two rounds passed")
        browser.close()
