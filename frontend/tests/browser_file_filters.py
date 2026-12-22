"""验证文件筛选失败、请求交错及恢复后的操作对象。全部 API 均在浏览器内受控。"""
import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


def verify(browser, url, round_number, picker, output):
    surface = "picker" if picker else "files"
    old_name, new_name = (f"{label}文件-{round_number}.pdf" for label in ("甲", "乙"))
    old_id, new_id = (f"{label}-{round_number}" for label in ("old", "new"))
    now = "2026-11-24T00:00:00Z"
    library = {"id": "library", "name": "验收库", "can_manage": True, "owner_id": "member",
               "visibility": "private", "revision": 1, "document_count": 0, "ready_count": 0,
               "processing_count": 0, "effective_actions": ["kb.update"], "created_at": now}
    files = [{"id": identifier, "name": name, "status": "ready", "created_at": now,
              "owner_id": "member", "size_bytes": 8}
             for identifier, name in [(old_id, old_name), (new_id, new_name)]]
    files.extend({**files[0], "id": f"extra-{i}", "name": f"附录{i}.pdf"} for i in range(19))
    actions, requests, errors = [], [], []
    context = browser.new_context(viewport={"width": 1440, "height": 900},
                                  reduced_motion="reduce", service_workers="block")
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))

    def handle(route):
        address = urlsplit(route.request.url)
        path = address.path.removeprefix("/api/v1")
        method = route.request.method
        if path == "/auth/refresh":
            body = {"access_token": "qa"}
        elif path == "/auth/me":
            body = {"id": "user", "membership_id": "member", "display_name": "验收成员",
                    "username": "qa", "org": {"id": "org", "name": "隔离组织"}, "authz_version": 1,
                    "permissions": ["rag:read", "rag:write", "files:read", "files:write"]}
        elif path == "/rag/knowledge-bases":
            body = {"items": [library], "page": 1, "page_size": 12, "total": 1}
        elif path == "/rag/options":
            body = {"embedding_models": [], "rerank_models": [], "formats": [".pdf"],
                    "worker_online": True, "ocr_available": True, "max_upload_bytes": 20971520}
        elif path == "/rag/knowledge-bases/library/documents":
            body = {"items": [], "page": 1, "page_size": 20, "total": 0}
        elif path == "/files" and method == "GET":
            params = parse_qs(address.query)
            query = params.get("q", [""])[0]
            number = int(params.get("page", ["1"])[0])
            requests.append(query)
            items = [file for file in files if query in file["name"]]
            body = {"items": items[(number-1)*20:number*20], "page": number, "page_size": 20, "total": len(items)}
        elif path.endswith("/download") and method == "GET":
            actions.append(["download", path.split("/")[2]])
            route.fulfill(body=b"qa bytes")
            return
        elif path.startswith("/files/") and method == "DELETE":
            identifier = path.split("/")[2]
            actions.append(["delete", identifier])
            files[:] = [file for file in files if file["id"] != identifier]
            body = {"ok": True}
        elif path == "/rag/index-jobs" and method == "POST":
            actions.append(["add", *route.request.post_data_json["file_ids"]])
            body = {"queued_count": 1, "reused_count": 0}
        else:
            errors.append(f"{method} {path}")
            route.abort()
            return
        route.fulfill(json=body)

    context.route("**/api/v1/**", handle)
    path = "/knowledge?kb=library" if picker else "/files"
    page.goto(url.rstrip("/") + path)
    if picker:
        page.get_by_role("button", name="从文件空间加入").click()
        panel = page.locator(".knowledge-modal")
        rows = panel.locator(".knowledge-picker label")
        old_control = rows.filter(has_text=old_name).get_by_role("checkbox")
    else:
        panel = page.locator(".files-page")
        rows = panel.locator("tbody tr")
        old_control = panel.get_by_role("checkbox", name="选择文件 " + old_name)
        page.locator("#file-knowledge-target").click()
        page.locator(".n-base-select-option").get_by_text("验收库", exact=True).click()
    expect(rows).to_have_count(20)
    search_box = panel.get_by_role("textbox", name="搜索已有原件" if picker else "搜索文件名称")
    search_button = panel.get_by_role("button", name="搜索", exact=True)
    alert = panel.get_by_role("alert")

    def search(query):
        search_box.fill(query)
        search_button.click()

    def hold(query):
        held = []
        page.route("**/files?**", lambda route: held.append(route), times=1)
        with page.expect_request("**/files?**"):
            search(query)
        [request] = held
        assert parse_qs(urlsplit(request.request.url).query)["q"] == [query]
        return request

    def assert_unavailable():
        expect(rows).to_have_count(0)
        expect(panel.locator(".table-footer")).to_be_hidden()
        expect(panel.get_by_role("button", name="加入知识库", exact=True)).to_have_count(0)
        expect(panel.get_by_role("button", name="加入 1 份文件", exact=True)).to_have_count(0)
        expect(old_control).to_have_count(0)
        expect(panel.get_by_role("button", name="下载 " + old_name)).to_have_count(0)
        expect(panel.get_by_role("button", name="删除 " + old_name)).to_have_count(0)

    def screenshot(stage):
        if output:
            page.screenshot(path=output / f"qa10-{surface}-{round_number}-{stage}.png")

    # 同一筛选的正常翻页保留跨页多选，提交新的条件才清除旧选择。
    old_control.click()
    panel.locator(".table-footer .n-pagination-item--button").last.click()
    expect(rows).to_have_count(1)
    rows.get_by_role("checkbox").click()
    count_label = "加入 2 份文件" if picker else "已选 2 份"
    expect(panel.get_by_text(count_label, exact=True)).to_be_visible()
    search("甲")
    expect(rows).to_have_count(1)
    expect(old_control).not_to_be_checked()
    old_control.click()
    if picker:
        expect(panel.get_by_role("button", name="加入 1 份文件")).to_be_enabled()
    else:
        expect(panel.locator(".panel-toolbar").get_by_role("button", name="加入知识库")).to_be_enabled()
    target = hold("乙")
    assert_unavailable()
    target.fulfill(status=503, json={"error": {"message": "文件服务暂时不可用"}})
    expect(alert).to_contain_text("筛选失败，请重试")
    assert_unavailable()
    screenshot("503")
    search_box.fill("尚未提交")
    alert.get_by_role("button", name="重试").click()
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text(new_name)
    assert requests[-1] == "乙"

    # 先发出的甲查询在乙成功后到达，不能覆盖乙，也不能恢复旧选择。
    late = hold("甲")
    assert_unavailable()
    search("乙")
    expect(rows).to_contain_text(new_name)
    with page.expect_response(lambda response: response.url == late.request.url) as old_response:
        late.fulfill(json={"items": files[:1], "page": 1, "page_size": 20, "total": 1})
    assert old_response.value.json()["items"][0]["id"] == old_id
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text(new_name)
    expect(old_control).to_have_count(0)
    expect(alert).to_be_hidden()
    expect(rows.get_by_role("checkbox")).not_to_be_checked()
    assert actions == []
    screenshot("recovered")
    if picker:
        rows.get_by_role("checkbox").click()
        panel.get_by_role("button", name="加入 1 份文件").click()
        expect(panel).to_be_hidden()
        assert actions == [["add", new_id]]
    else:
        with page.expect_download():
            panel.get_by_role("button", name="下载 " + new_name).click()
        panel.get_by_role("button", name="删除 " + new_name).click()
        page.get_by_role("dialog").get_by_role("button", name="删除", exact=True).click()
        expect(panel.get_by_text("没有匹配的文件", exact=True)).to_be_visible()
        assert actions == [["download", new_id], ["delete", new_id]]
    assert not errors, errors
    context.close()
    return {"round": round_number, "path": path, "source": old_id, "target": new_id,
            "rows_during_loading": 0, "rows_after_503": 0, "old_actions_available": 0,
            "cross_page_selection_before_filter": 2, "retry_query": "乙",
            "rows_after_late_response": [new_id], "actions": actions}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:15173")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results = [verify(browser, args.base_url, number, picker, args.output)
                   for number in (1, 2) for picker in (False, True)]
        browser.close()
    record = json.dumps({"status": "passed", "mode": "Chromium with controlled API",
                         "rounds": results}, ensure_ascii=False, indent=2)
    if args.output:
        (args.output / "qa10-file-filters.json").write_text(record + "\n", encoding="utf-8")
    print(record)
