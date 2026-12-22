"""在隔离的文件空间和知识库页面检查筛选空态、请求编号和并行下载。"""
import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


class Resources:
    def __init__(self, browser, origin, number, output=None):
        self.origin = origin.rstrip("/")
        self.permissions = ["files:read", "files:write", "rag:read", "rag:write"]
        self.evidence = output if number == 1 else None
        self.context = browser.new_context(viewport={"width": 1440, "height": 980},
                                           permissions=["clipboard-read", "clipboard-write"],
                                           reduced_motion="reduce", service_workers="block")
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.filenames = [f"{key}原件-{number}.txt" for key in ("甲", "乙")]
        self.bases = [dict(id="library", name=f"工作库-{number}", owner_id="member", can_manage=True,
                           visibility="private", revision=1, document_count=1, ready_count=1,
                           processing_count=0, effective_actions=["kb.update"])]
        self.docs = [dict(id="doc", knowledge_base_id="library", file_id="a", name=self.filenames[0],
                          status="ready", file_status="ready", stage="ready", size_bytes=10,
                          version=1, active_version=1, chunk_count=1, effective_actions=[])]
        self.failure = None
        self.failure_headers = {}
        self.attempts = []
        self.pending = []
        self.downloads = []
        self.page.on("download", lambda d: self.downloads.append(d.suggested_filename))
        self.context.route("**/api/v1/**", self.handle)

    def handle(self, route):
        url = urlsplit(route.request.url)
        path = url.path.removeprefix("/api/v1")
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if path == "/auth/refresh":
            response = {"access_token": "synthetic"}
        elif path == "/auth/me":
            response = dict(id="user", username="qa", membership_id="member", display_name="隔离测试",
                            org={"id": "org", "name": "验收组织"}, authz_version=1,
                            permissions=self.permissions)
        elif path == "/rag/options":
            response = dict(embedding_models=[], rerank_models=[], formats=[".txt"], worker_online=True)
        elif path == "/rag/access/groups":
            response = {"items": []}
        elif path == "/rag/access/options":
            response = {"members": []}
        elif path == "/rag/knowledge-bases":
            items = [b for b in self.bases if query.get("q", "") in b["name"]]
            response = dict(items=items, total=len(items), page=1, page_size=12)
        elif path == "/rag/knowledge-bases/library":
            response = self.bases[0]
        elif path == "/rag/knowledge-bases/library/documents":
            items = [d for d in self.docs if query.get("q", "") in d["name"]
                     and query.get("status", d["status"]) == d["status"]
                     and query.get("document_id", d["id"]) == d["id"]]
            response = dict(items=items, total=len(items), page=1, page_size=20)
        elif path == "/files":
            if self.failure is not None:
                route.fulfill(status=500, headers=self.failure_headers, json={"error": self.failure})
                return
            files = [dict(id=key, name=name, owner_id="member", size_bytes=10,
                          created_at="2026-11-24T00:00:00Z", status="ready", knowledge_bases=[])
                     for key, name in zip(("a", "b"), self.filenames)]
            response = dict(items=files, total=len(files), page=1, page_size=20)
        elif path in ("/files/a/download", "/files/b/download"):
            key = path.split("/")[2]
            self.attempts.append(key)
            self.pending.append((key, route))
            return
        else:
            self.errors.append(f"{route.request.method} {path}")
            route.abort()
            return
        route.fulfill(json=response)

    def visit(self, path):
        self.page.goto(self.origin + path)

    def screenshot(self, filename):
        if self.evidence:
            self.page.screenshot(path=self.evidence / filename)

    def close(self):
        self.context.close()
        assert not self.errors, self.errors


def check_downloads(resources, number):
    page = resources.page
    resources.visit("/files")
    a, b = [page.get_by_role("button", name="下载 " + name, exact=True) for name in resources.filenames]
    a.dblclick()
    expect(a).to_be_disabled()
    expect(a).to_have_attribute("aria-busy", "true")
    expect(b).to_be_enabled()
    b.click()
    expect(b).to_be_disabled()
    resources.screenshot("qa11-downloads-pending.png")
    page.wait_for_timeout(500)
    assert resources.attempts == ["a", "b"]
    ra, rb = [r for _, r in resources.pending]
    with page.expect_download():
        rb.fulfill(body="b")
    expect(b).to_be_enabled()
    expect(a).to_be_disabled()
    with page.expect_download():
        ra.fulfill(body="a")
    expect(a).to_be_enabled()
    assert resources.downloads == resources.filenames[::-1]
    for success in (False, True):
        with page.expect_request("**/files/a/download"):
            a.click()
        route = resources.pending[-1][1]
        if success:
            with page.expect_download():
                route.fulfill(body="retry")
        else:
            route.fulfill(status=503, json={"error": {"message": "下载暂时失败"}})
            expect(page.get_by_text("下载暂时失败", exact=True)).to_be_visible()
        expect(a).to_be_enabled()
    assert resources.attempts == ["a", "b", "a", "a"]
    assert resources.downloads == [resources.filenames[1], resources.filenames[0], resources.filenames[0]]
    return dict(round=number, rapid_double_click_download_gets=1, concurrent_files=2,
                request_ids=resources.attempts, download_filenames=resources.downloads,
                retry_after_failure="success")


def check_id(resources, number):
    page = resources.page
    ident = f"2ad23cef-bf3a-4259-b2a3-{number:012d}"
    message = "服务暂时无法处理请求，请凭请求编号联系管理员"
    resources.failure = dict(code="INTERNAL_ERROR", message=message, request_id=ident)
    resources.visit("/files")
    error = page.get_by_role("alert")
    code = error.locator("code")
    expect(code).to_have_text(ident)
    resources.screenshot("qa12-request-id.png")
    code.dblclick()
    page.keyboard.press("Control+c")
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied == ident, (copied, ident)
    resources.failure = dict(code="INTERNAL_ERROR", message=message)
    header_id = f"header-{ident}"
    resources.failure_headers = {"X-Request-ID": header_id}
    error.get_by_role("button", name="重试").click()
    expect(code).to_have_text(header_id)
    resources.failure_headers = {}
    error.get_by_role("button", name="重试").click()
    expect(code).to_have_count(0)
    expect(error).not_to_contain_text("请求编号")
    expect(error).to_contain_text("重试")
    no_id_message = error.inner_text()
    resources.failure = None
    error.get_by_role("button", name="重试").click()
    expect(error).to_be_hidden()
    expect(page.locator("tbody tr")).to_have_count(2)
    return dict(round=number, server_id=ident, clipboard=copied, header_only_id=header_id,
                no_id_message=no_id_message, retry_rows=2)


def check_empty(resources, number):
    page = resources.page
    directory = page.locator(".knowledge-directory")
    docs = page.locator("#knowledge-doc-panel")
    rows = docs.locator("tbody tr")
    held = []
    page.route("**/library/documents?**", lambda route: held.append(route), times=1)
    with page.expect_request("**/library/documents?**"):
        resources.visit("/knowledge?kb=library")
    expect(docs.locator(".empty-state")).to_be_hidden()
    held[0].fulfill(status=503, json={"error": {"message": "文档服务暂时不可用"}})
    expect(docs).to_contain_text("文档服务暂时不可用")
    expect(docs.locator(".empty-state")).to_be_hidden()
    page.get_by_role("button", name="刷新", exact=True).click()
    expect(rows).to_have_count(1)
    doc_name = docs.get_by_role("textbox", name="搜索知识文档名称")
    lib_name = directory.get_by_role("textbox", name="搜索知识库")
    # 两个筛选同时为零时，清除任一筛选都不能重置另一处。
    doc_name.fill("没有这份文件")
    docs.get_by_role("button", name="搜索", exact=True).click()
    expect(docs.get_by_text("没有匹配的文档", exact=True)).to_be_visible()
    lib_name.fill("没有这个库")
    directory.get_by_role("button", name="查找知识库").click()
    expect(directory.get_by_text("没有匹配的知识库", exact=True)).to_be_visible()
    resources.screenshot("qa13-filtered-empty.png")
    directory.get_by_role("button", name="清除筛选").click()
    expect(directory.locator(".knowledge-choice")).to_have_count(1)
    expect(docs.get_by_text("没有匹配的文档", exact=True)).to_be_visible()
    docs.get_by_role("button", name="清除筛选").click()
    expect(rows).to_contain_text(resources.filenames[0])
    expect(doc_name).to_have_value("")
    # 状态与 URL 的文档定位也属于已提交的筛选。
    page.get_by_role("button", name="查看处理失败的文档").click()
    expect(docs.get_by_text("没有匹配的文档", exact=True)).to_be_visible()
    docs.get_by_role("button", name="清除筛选").click()
    expect(rows).to_have_count(1)
    resources.visit("/knowledge?kb=library&doc=missing")
    expect(docs.get_by_text("没有匹配的文档", exact=True)).to_be_visible()
    docs.get_by_role("button", name="清除筛选").click()
    expect(page).to_have_url(resources.origin + "/knowledge?kb=library")
    expect(rows).to_have_count(1)
    # 确认真实空库；未提交的输入不会改变空态含义。
    resources.docs = []
    resources.bases[0]["document_count"] = resources.bases[0]["ready_count"] = 0
    page.reload()
    expect(docs.get_by_text("加入第一份知识资料", exact=True)).to_be_visible()
    doc_name.fill("尚未提交")
    expect(docs.get_by_text("加入第一份知识资料", exact=True)).to_be_visible()
    resources.bases = []
    resources.visit("/knowledge")
    expect(directory).to_contain_text("还没有可用知识库")
    expect(directory.get_by_role("button", name="清除筛选")).to_have_count(0)
    return dict(round=number, search_document_empty="没有匹配的文档", search_directory_empty="没有匹配的知识库",
                retained_other_filter=True, restored_doc=resources.filenames[0], unmatched_status=True,
                deep_link_cleared_to="/knowledge?kb=library", real_empty_document="加入第一份知识资料",
                real_empty_directory="还没有可用知识库")


def check_empty_actions(resources, number):
    resources.bases.clear()
    resources.permissions.append("groups:manage")
    page = resources.page
    page.set_viewport_size({"width": 390, "height": 844})
    resources.visit("/knowledge")
    empty = page.locator(".data-panel.empty-state").filter(has_text="让项目资料参与回答")
    header = page.locator(".page-heading")
    create = empty.get_by_role("button", name="新建知识库", exact=True)
    manage = header.get_by_role("button", name="项目组管理", exact=True)
    expect(empty.get_by_role("button")).to_have_count(1)
    expect(page.get_by_role("button", name="项目组管理", exact=True)).to_have_count(1)
    create.click()
    expect(page.get_by_role("textbox", name="知识库名称")).to_be_editable()
    page.get_by_role("button", name="取消", exact=True).click()
    manage.click()
    expect(page.get_by_role("button", name="新建项目组")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_be_hidden()

    resources.permissions = ["rag:read"]
    page.reload()
    expect(empty).to_be_visible()
    expect(page.get_by_role("button", name="新建知识库", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="项目组管理", exact=True)).to_have_count(0)
    return dict(round=number, viewport_width=390, empty_actions=["新建知识库"],
                group_entry="页首", opened_forms=2, read_only_actions=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for issue, check in [("qa11", check_downloads), ("qa12", check_id), ("qa13", check_empty),
                             ("s01", check_empty_actions)]:
            rounds = []
            for number in (1, 2):
                resources = Resources(browser, args.base_url, number, args.output)
                try:
                    rounds.append(check(resources, number))
                finally:
                    resources.close()
            result = dict(status="passed", browser=browser.version,
                          mode="isolated Chromium and Vue, synthetic API responses", rounds=rounds)
            if args.output:
                (args.output / f"{issue}-regression.json").write_text(
                    json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(issue, len(rounds), "rounds passed")
        browser.close()


if __name__ == "__main__":
    main()
