"""验证评测取消的确认、失败重试及终态回显。浏览器内的 API 仅操作合成批次。"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def make_run(run_id, title, status):
    return {
        "id": run_id, "title": title, "status": status, "verdict": "incomplete",
        "metrics": {"finished": 0, "planned": 1}, "config": {"trials": 1},
        "snapshot": {"agent": {"name": "合成专家", "version": 1}, "model": {"name": "测试模型"},
                     "dataset_name": "隔离题库", "dataset_version": 1},
        "created_at": "2026-11-24T00:00:00Z", "trials": [],
    }


def verify_round(browser, base_url, number, evidence):
    active_status = "queued" if number == 1 else "running"
    target = make_run(f"target-{number}", f"巡检验证批次 {number}", active_status)
    retry = make_run(f"retry-{number}", f"恢复验证批次 {number}", active_status)
    records = {item["id"]: item for item in [target, retry]}
    posts, pending, unexpected, errors = [], [], [], []

    def api(route):
        path = urlsplit(route.request.url).path.removeprefix("/api/v1")
        if path == "/auth/refresh":
            data = {"access_token": "test"}
        elif path == "/auth/me":
            data = {"id": "qa", "username": "qa", "display_name": "隔离验收", "membership_id": "qa",
                    "org": {"id": "qa", "name": "QA"}, "authz_version": 1, "is_system_admin": True,
                    "permissions": ["evaluations:read", "evaluations:run"]}
        elif path == "/agents/executors":
            data = {"items": []}
        elif path == "/evaluations/options":
            data = {"agents": [], "models": [], "worker_online": True, "dimensions": []}
        elif path == "/evaluations/datasets":
            data = {"items": [], "total": 0}
        elif path == "/evaluations/runs":
            data = {"items": list(records.values()), "total": len(records)}
        elif path.removeprefix("/evaluations/runs/") in records:
            data = records[path.rsplit("/", 1)[1]]
        elif path.endswith("/cancel") and route.request.method == "POST":
            posts.append(path.split("/")[-2])
            pending.append(route)
            return
        else:
            unexpected.append((route.request.method, path))
            route.abort()
            return
        route.fulfill(json=data)

    context = browser.new_context(reduced_motion="reduce", viewport={"width": 1440, "height": 900})
    context.route("**/api/v1/**", api)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base_url.rstrip("/") + "/admin/evaluations")
    dialog = page.get_by_role("dialog", name="取消评测批次")
    cancel = page.get_by_role("button", name="取消评测", exact=True)
    safe = dialog.get_by_role("button", name="继续评测", exact=True)
    confirm = dialog.get_by_role("button", name="确认取消评测", exact=True)

    def open_dialog(item):
        cancel.click()
        expect(dialog).to_contain_text(item["title"])
        expect(dialog).to_contain_text("排队和运行中的试次将停止，已完成试次的结果将保留")
        expect(safe).to_be_focused()

    def submit(item):
        with page.expect_request(f"**/evaluations/runs/{item['id']}/cancel"):
            confirm.click()
        expect(confirm).to_be_disabled()
        return pending.pop()

    page.get_by_role("link", name=target["title"], exact=True).click()
    for action in ("Escape", "Enter", "continue", "backdrop"):
        open_dialog(target)
        if evidence and action == "Escape":
            page.screenshot(path=evidence / f"qa25-confirm-{number}.png")
        if action == "continue":
            safe.click()
        elif action in ("Escape", "Enter"):
            page.keyboard.press(action)
        else:
            page.mouse.click(5, 5)
        expect(dialog).to_be_hidden()
        expect(cancel).to_be_focused()
        assert not posts

    open_dialog(target)
    page.go_back()
    expect(dialog).to_be_hidden()
    page.get_by_role("link", name=target["title"], exact=True).click()
    assert not posts

    open_dialog(target)
    held = submit(target)
    confirm.evaluate("(button) => { button.click(); button.click() }")
    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    expect(safe).to_be_disabled()
    target["status"] = "cancelled"
    held.fulfill(json=target)
    expect(dialog).to_be_hidden()
    expect(page.locator(".eval-detail-title")).to_contain_text("执行状态：已取消")
    expect(cancel).to_be_hidden()
    page.get_by_role("button", name="返回任务").click()
    row = page.get_by_role("row").filter(has_text=target["title"])
    expect(row.get_by_role("cell").nth(2)).to_have_text("已取消")
    if evidence:
        page.screenshot(path=evidence / f"qa25-list-{number}.png")
    assert posts == [target["id"]]

    page.get_by_role("link", name=retry["title"], exact=True).click()
    open_dialog(retry)
    failed = submit(retry)
    failed.fulfill(status=503, json={"error": {"message": "评测服务暂不可用"}})
    expect(dialog.get_by_role("alert")).to_contain_text("评测服务暂不可用")
    expect(confirm).to_be_enabled()
    # 服务端已自行结束时，确认响应须显示实际终态。
    successful_retry = submit(retry)
    retry["status"] = "completed"
    successful_retry.fulfill(json=retry)
    expect(dialog).to_be_hidden()
    expect(page.locator(".eval-detail-title")).to_contain_text("执行状态：执行结束")
    expect(cancel).to_be_hidden()
    assert posts == [target["id"], retry["id"], retry["id"]]
    assert not pending and not unexpected and not errors, (pending, unexpected, errors)
    context.close()
    return {"round": number, "run": target["title"], "initial_status": active_status,
            "default_focus": "继续评测", "safe_exits": ["Escape", "默认焦点回车", "继续评测", "遮罩", "浏览器后退"],
            "posts_after_safe_exits": 0, "posts_after_repeated_confirmation": posts.count(target["id"]),
            "detail_status": "已取消", "list_status": "已取消", "separate_retry_batch": retry["title"],
            "retry_statuses": [503, 200], "retry_terminal_status": "执行结束", "unexpected_api": unexpected,
            "page_errors": errors}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:15173")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        report = {"mode": "isolated Chromium with controlled API responses", "browser": browser.version,
                  "route": "/admin/evaluations", "rounds": [
                      verify_round(browser, args.base_url, n, args.evidence) for n in [1, 2]]}
        browser.close()
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.evidence:
        (args.evidence / "qa25-regression.json").write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
