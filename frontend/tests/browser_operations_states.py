"""在隔离浏览器控制健康、统计、日志响应时序，核对失败及恢复后的真实 DOM。"""
import argparse
import json
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


class ControlledPage:
    def __init__(self, browser, base_url, number, evidence):
        self.base_url = base_url
        self.evidence = evidence
        self.context = browser.new_context(viewport={"width": 1440, "height": 920}, reduced_motion="reduce")
        self.page = self.context.new_page()
        self.page.set_default_timeout(6000)
        self.pending, self.errors = [], []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

        def intercept(route):
            path = urlsplit(route.request.url).path.removeprefix("/api/v1")
            if path == "/auth/refresh":
                route.fulfill(json={"access_token": "qa"})
            elif path == "/auth/me":
                route.fulfill(json={"id": "qa", "membership_id": f"qa-{number}", "username": "qa",
                                    "display_name": "隔离验收", "org": {"id": "qa", "name": "验收组织"},
                                    "is_system_admin": True, "authz_version": 1,
                                    "permissions": ["system:read", "stats:read", "logs:read"]})
            elif path == "/agents/executors":
                route.fulfill(json={"items": []})
            elif path in ("/stats/overview", "/system/health", "/logs/audit", "/logs/login", "/logs/request"):
                self.pending.append(route)
            else:
                self.errors.append(f"unexpected {route.request.method} {path}")
                route.abort()
        self.page.route("**/api/v1/**", intercept)

    def navigate(self, path):
        self.page.goto(self.base_url + path, wait_until="domcontentloaded")

    def take(self, suffix):
        deadline = time.monotonic() + 15
        while not self.pending and time.monotonic() < deadline:
            self.page.wait_for_timeout(15)
        assert self.pending, (suffix, self.page.url, self.errors)
        route = self.pending.pop(0)
        assert route.request.url.endswith(suffix), route.request.url
        return route

    def deliver(self, route, body, status=200):
        with self.page.expect_request_finished(lambda req: req == route.request):
            route.fulfill(json=body, status=status)
        self.page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

    def screenshot(self, name):
        if self.evidence:
            self.page.screenshot(path=self.evidence / name)


def failure(label):
    return {"error": {"code": "QA_UNAVAILABLE", "message": label}}


def health(run, number, baseline):
    p = run.page
    run.navigate("/system")
    dep = {key: "healthy" for key in ("postgresql", "redis", "minio", "milvus")}
    run.deliver(run.take("/system/health"), {"dependencies": dep, "version": f"before-{number}"})
    cards = p.locator(".dependency-grid").get_by_text("连接正常", exact=True)
    expect(cards).to_have_count(4)
    refresh = p.get_by_role("button", name="重新检查")
    refresh.click()
    run.deliver(run.take("/system/health"), failure("健康接口暂不可用"), 503)
    err = p.locator(".inline-error")
    expect(err).to_contain_text("健康接口暂不可用")
    result = {"round": number, "initial_healthy_cards": 4, "failed_cards": cards.count(),
              "failed_banner_count": p.get_by_text("基础服务连接正常", exact=True).count(), "error": err.inner_text()}
    if baseline:
        assert result["failed_cards"] == 4 and result["failed_banner_count"] == 1
    else:
        assert result["failed_cards"] == result["failed_banner_count"] == 0
        expect(err).to_contain_text("本次检查失败，当前状态未知")
        run.screenshot(f"qa17-unknown-{number}.png")
    refresh.click()
    run.deliver(run.take("/system/health"), {"dependencies": {**dep, "redis": "unavailable"}, "version": f"after-{number}"})
    expect(cards).to_have_count(3)
    expect(p.locator(".system-banner")).to_contain_text(f"after-{number}")
    result["recovered_healthy_cards"] = cards.count()
    result["recovered_banner"] = p.locator(".system-banner").inner_text()
    return result


def stats_row(users, minute):
    return {"users": users, "conversations": 8, "files": 3, "storage_bytes": 2048,
            "requests_7d": users, "error_rate": 0, "avg_latency_ms": 15, "trend": [],
            "as_of": f"2026-11-24T04:{minute:02d}:00Z"}


def stats(run, number, baseline):
    p = run.page
    run.navigate("/stats")
    initial = 10 * number
    run.deliver(run.take("/stats/overview"), stats_row(initial, 10))
    count = p.locator(".stats-metrics article").first.locator("strong")
    time_text = p.locator(".page-footnote")
    expect(count).to_have_text(f"{initial}人")
    refresh = p.get_by_role("button", name="更新数据")
    def two_requests():
        # 在一次浏览器事件循环内触发连续点击，覆盖 DOM 禁用态生效前已发出的请求。
        refresh.evaluate("(b) => { b.click(); b.click() }")
        return run.take("/stats/overview"), run.take("/stats/overview")
    a, b = two_requests()
    if not baseline:
        expect(refresh).to_have_attribute("aria-busy", "true")
    run.deliver(b, stats_row(initial + 2, 12))
    expect(count).to_have_text(f"{initial+2}人")
    expect(time_text).to_contain_text("12:12")
    run.deliver(a, stats_row(initial + 1, 11))
    expected = initial + (1 if baseline else 2)
    expect(count).to_have_text(f"{expected}人")
    if not baseline:
        # 动画过程中的各位数字对读屏器隐藏，只暴露最新快照及单位。
        summary = p.locator(".request-summary dd").first
        expect(summary).to_match_aria_snapshot(f'- definition: "{expected}次"')
    expect(time_text).to_contain_text("12:11" if baseline else "12:12")
    result = {"round": number, "newer_first": initial + 2, "after_older_success": count.inner_text(), "footnote": time_text.inner_text()}
    if not baseline:
        run.screenshot(f"qa18-latest-{number}.png")
    a, b = two_requests()
    run.deliver(b, stats_row(initial + 3, 13))
    run.deliver(a, failure("旧统计请求失败"), 503)
    result["stale_error_visible"] = p.locator(".inline-error").count()
    assert result["stale_error_visible"] == int(baseline)
    if not baseline:
        a, b = two_requests()
        run.deliver(a, stats_row(initial + 4, 14))
        expect(refresh).to_have_attribute("aria-busy", "true")
        expect(count).to_have_text(f"{initial+3}人")
        run.deliver(b, failure("当前统计请求失败"), 503)
        expect(refresh).to_have_attribute("aria-busy", "false")
        expect(p.get_by_role("alert")).to_contain_text("当前统计请求失败")
        p.get_by_role("button", name="重试").click()
        run.deliver(run.take("/stats/overview"), stats_row(initial+5, 15))
        expect(count).to_have_text(f"{initial+5}人")
        expect(time_text).to_contain_text("12:15")
        expect(p.get_by_role("alert")).to_have_count(0)
        result.update(loading_until_latest=True, retry_users=count.inner_text(), retry_time=time_text.inner_text())
    return result


def logs(run, number, baseline):
    p = run.page
    run.navigate("/logs")
    total = number + 25
    row = {"id": "audit", "request_id": "test-audit", "actor": "审计成员", "action": "user.create",
           "resource_type": "member", "created_at": "2026-11-24T04:00:00Z"}
    run.deliver(run.take("/logs/audit?page=1"), {"items": [row], "total": total})
    footer = p.locator(".table-footer")
    expect(footer).to_contain_text(f"共 {total} 条记录")
    p.get_by_role("tab", name="登录记录").click()
    pending = run.take("/logs/login?page=1")
    if not baseline:
        expect(footer).to_have_count(0)
    run.deliver(pending, failure("登录记录接口暂不可用"), 503)
    expect(p.locator(".inline-error")).to_contain_text("登录记录接口暂不可用")
    expect(p.locator("tbody tr")).to_have_count(0)
    result = {"round": number, "audit_total": total, "failed_login_rows": 0,
              "footer_after_503": footer.all_inner_texts(), "pagination_after_503": p.locator(".n-pagination").count()}
    if baseline:
        expect(footer).to_contain_text(f"共 {total} 条记录")
    else:
        assert not result["footer_after_503"] and result["pagination_after_503"] == 0
        run.screenshot(f"qa24-unknown-count-{number}.png")
    p.get_by_role("button", name="重试").click()
    login = {"id": "login", "created_at": row["created_at"], "username": f"login-user-{number}",
             "success": True, "reason": "success", "ip": "127.0.0.1"}
    run.deliver(run.take("/logs/login?page=1"), {"items": [login], "total": 1})
    expect(footer).to_contain_text("共 1 条记录")
    expect(p.locator("tbody")).to_contain_text(login["username"])
    result.update(retry_username=login["username"], retry_total=1)
    if not baseline:
        p.get_by_role("tab", name="操作审计").click()
        old = run.take("/logs/audit?page=1")
        p.get_by_role("tab", name="接口请求").click()
        run.deliver(run.take("/logs/request?page=1"), {"items": [], "total": 0})
        run.deliver(old, {"items": [row], "total": total})
        expect(footer).to_contain_text("共 0 条记录")
        expect(p.locator("tbody tr")).to_have_count(0)
        expect(p.get_by_text("还没有相关记录", exact=True)).to_be_visible()
        result["total_after_late_audit"] = 0
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:15173")
    parser.add_argument("--baseline", action="store_true", help="在未修复的前端核对原始现象")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for issue, check in (("17", health), ("18", stats), ("24", logs)):
            report = {"browser": browser.version, "mode": "isolated Chromium with controlled API responses",
                      "stage": "before" if args.baseline else "fixed", "rounds": []}
            for n in (1, 2):
                run = ControlledPage(browser, args.base_url.rstrip("/"), n, args.evidence)
                report["rounds"].append(check(run, n, args.baseline))
                assert not run.pending and not run.errors, (run.pending, run.errors)
                run.context.close()
            if args.evidence:
                (args.evidence / f"qa{issue}-{report['stage']}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"QA-{issue} {report['stage']} verified {len(report['rounds'])} rounds", flush=True)
        browser.close()
