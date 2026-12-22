"""Verify catalog folder review with all API calls handled by in-memory fixtures."""
import argparse
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def preview(revision):
    def item(kind, key, name, action, **fields):
        return dict({"kind": kind, "key": key, "name": name, "path": f"{kind}s/{key}",
                     "action": action, "description": "测试说明", "instructions": "本次指令 <em>纯文本</em>",
                     "previous_instructions": None, "members": [], "execution": "parallel",
                     "skills": [], "reason": ""}, **fields)

    items = [
        item("skill", "outline", "文稿规划", "create", path="skills/outline/SKILL.md",
             skill_package={"name": "paper-planner", "version": f"1.1.{revision}", "file_count": 5,
                            "sha256": "b" * 64, "has_icon": True, "scripts": 1,
                            "resources": ["references/guide/first.md", "templates/form.txt"],
                            "warnings": ["工具需单独授权"], "blockers": ["需要专用环境"] if revision == 1 else []}),
        item("expert", "writer", "写作专家", "update", previous_instructions="原先的规程", skills=["outline"]),
        item("team", "group", f"专家团 {revision}", "update", members=["writer", "reviewer"]),
        item("team", "bundle", "复核小组", "create",
             path="plugins/bundle/.codebuddy-plugin/plugin.json", execution="sequential", skills=["outline"],
             plugin={"name": "bundle", "version": f"2.0.{revision}", "entry": "lead",
                     "skills": ["check-facts"], "members": ["editor", "checker"],
                     "warnings": ["包内脚本不会运行"], "blockers": ["缺少依赖"] if revision == 1 else [],
                     "file_count": 7, "sha256": "a" * 64}),
        item("expert", "reviewer", "审校专家", "unchanged"),
        item("skill", "legacy", "历史技能", "missing", instructions=""),
    ]
    if revision == 1:
        items.append(item("expert", "duplicate", "重名专家", "conflict", reason="标识已被其他定义使用"))
    return {"directory": "/server/catalog/example", "items": items,
            "digest": str(revision) * 64, "can_publish": revision != 1}


def verify(base_url):
    reads, writes, unexpected, errors, lists = [], [], [], [], []
    permissions = ["agents:manage", "skills:manage"]

    def api(route):
        request = route.request
        path = urlsplit(request.url).path.removeprefix("/api/v1")
        if path == "/auth/refresh":
            data = {"access_token": "mock"}
        elif path == "/auth/me":
            data = {"id": "test", "membership_id": "test", "display_name": "QA", "username": "test",
                    "org": {"id": "test", "name": "QA"}, "authz_version": 1,
                    "is_system_admin": True, "permissions": permissions}
        elif path == "/agents/executors":
            data = {"items": []}
        elif path in ("/admin/agents", "/admin/skills"):
            lists.append(path)
            data = {"items": [], "total": 0, "page": 1, "page_size": 20}
        elif path == "/admin/catalog-folders/preview" and request.method == "GET":
            reads.append(request.url)
            data = preview(len(reads))
        elif path == "/admin/catalog-folders/publish" and request.method == "POST":
            writes.append(request.post_data_json)
            if len(writes) == 1:
                route.fulfill(status=409, json={"error": {"message": "目录内容变化"}})
                return
            data = {"published": 4}
        else:
            unexpected.append((request.method, path))
            route.abort()
            return
        route.fulfill(json=data)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(reduced_motion="reduce")
        page.route("**/api/v1/**", api)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script("""Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async path => { window.copiedPath = path }}
        })""")
        page.clock.install()
        page.goto(base_url.rstrip("/") + "/admin/agents-skills")
        def button(name):
            return page.get_by_role("button", name=name, exact=True)

        open_sync = button("目录同步")
        review = button("核对发布范围")
        submit = button("确认发布 4 项")
        expect(open_sync).to_be_visible()
        assert not reads
        open_sync.click()
        path = page.get_by_label("服务器目录", exact=True)
        expect(path).to_have_value("/server/catalog/example")
        expect(path).not_to_be_editable()
        button("复制路径").click()
        assert page.evaluate("window.copiedPath") == "/server/catalog/example"
        expect(page.get_by_text("标识已被其他定义使用")).to_be_visible()
        expect(page.get_by_text("文件缺失，保留现有版本")).to_be_visible()
        group = page.get_by_role("article", name="复核小组")
        expect(group).to_contain_text("无法发布 · 缺少依赖")
        standalone = page.get_by_role("article", name="文稿规划")
        expect(standalone).to_contain_text("无法发布 · 需要专用环境")
        guide = page.get_by_text("如何放置技能、专家和专家团模板")
        guide.click()
        for manifest in (".codebuddy-plugin/plugin.json", ".workbuddy-plugin/plugin.json"):
            expect(page.get_by_text(manifest, exact=True)).to_be_visible()
        expect(page.get_by_text("examples/workbuddy-skills/", exact=True)).to_be_visible()
        guide.click()
        expect(review).to_be_disabled()
        page.clock.fast_forward(5100)
        expect(page.get_by_text("专家团 2", exact=True)).to_be_visible()
        expect(page.get_by_text("成员（并行）· writer、reviewer")).to_be_visible()
        expect(group).to_contain_text("WorkBuddy 插件包 · bundle · 版本 2.0.2 · 7 个文件")
        expect(group).not_to_contain_text("缺少依赖")
        skill_fields = ("技能图标 · 包内图标", "脚本 · 1 个，仅归档，不执行",
                        "兼容性提示 · 工具需单独授权", "可读资源 · 2 项")
        expect(standalone).to_contain_text("WorkBuddy 独立技能包 · paper-planner · 版本 1.1.2 · 5 个文件")
        expect(standalone).not_to_contain_text("需要专用环境")
        for field in skill_fields:
            expect(standalone).to_contain_text(field)
        standalone.get_by_text("可读资源 · 2 项").click()
        expect(standalone.get_by_text("references/guide/first.md")).to_be_visible()
        expect(standalone.get_by_text("templates/form.txt")).to_be_visible()
        standalone.get_by_text("查看技能包 SHA-256").click()
        expect(standalone.get_by_text("b" * 64)).to_be_visible()
        package_fields = ("入口角色 · lead", "私有技能 · check-facts", "包内成员 · editor、checker",
                          "兼容性提示 · 包内脚本不会运行", "团队执行 · 串行", "关联技能 · outline")
        for field in package_fields:
            expect(group).to_contain_text(field)
        group.get_by_text("查看插件包 SHA-256").click()
        expect(group.get_by_text("a" * 64)).to_be_visible()
        writer = page.get_by_role("article", name="写作专家")
        expect(writer).to_contain_text("关联技能 · outline")
        writer.get_by_text("查看指令正文").click()
        expect(writer.get_by_text("本次指令 <em>纯文本</em>")).to_be_visible()
        expect(writer.get_by_text("原先的规程")).to_be_visible()
        button("刷新预览").click()
        expect(page.get_by_text("专家团 3", exact=True)).to_be_visible()
        review.click()
        scope = page.get_by_role("region", name="发布范围")
        expect(scope.get_by_role("listitem")).to_have_count(4)
        for name in ("写作专家", "文稿规划", "专家团 3", "复核小组", "版本 2.0.3", "版本 1.1.3", *package_fields, *skill_fields):
            expect(scope).to_contain_text(name)
        scope.get_by_text("可读资源 · 2 项").click()
        expect(scope.get_by_text("references/guide/first.md")).to_be_visible()
        expect(scope).not_to_contain_text("历史技能")
        expect(scope).not_to_contain_text("审校专家")
        page.clock.fast_forward(5500)
        assert len(reads) == 3 and not writes
        expect(scope).to_contain_text("版本 2.0.3")
        submit.click()
        expect(page.get_by_text("专家团 4", exact=True)).to_be_visible()
        expect(page.get_by_role("alert")).to_contain_text("本次未发布")
        expect(submit).not_to_be_visible()
        assert writes == [{"expected_digest": "3" * 64}]
        review.click()
        button("返回预览").click()
        expect(page.get_by_text("专家团 5", exact=True)).to_be_visible()
        assert len(writes) == 1
        review.click()
        with page.expect_request("**/admin/agents?**"):
            submit.click()
        expect(scope).not_to_be_visible()
        page.clock.fast_forward(5500)
        assert writes == [{"expected_digest": "3" * 64}, {"expected_digest": "5" * 64}]
        assert len(reads) == 5 and len(lists) == 2

        # A failed read must not allow the old digest through. A slow read may
        # not overlap another poll, or restore the preview after closing it.
        page.set_viewport_size({"width": 390, "height": 740})
        open_sync.click()
        expect(page.get_by_text("专家团 6", exact=True)).to_be_visible()
        group.get_by_text("查看插件包 SHA-256").click()
        assert group.evaluate("el => el.scrollWidth <= el.clientWidth")
        pattern = "**/admin/catalog-folders/preview"
        page.route(pattern, lambda route: route.fulfill(status=503, json={"error": {"message": "扫描失败"}}), times=1)
        button("刷新预览").click()
        expect(page.get_by_role("alert")).to_contain_text("扫描失败")
        expect(review).to_be_disabled()
        held = []
        page.route(pattern, lambda route: held.append(route), times=1)
        with page.expect_request(pattern):
            button("刷新预览").click()
        page.clock.fast_forward(11000)
        assert len(held) == 1 and len(reads) == 6
        page.locator(".modal-actions").get_by_role("button", name="关闭").click()
        expect(path).not_to_be_visible()
        open_sync.click()
        expect(page.get_by_text("专家团 7", exact=True)).to_be_visible()
        held[0].fulfill(json=preview(8))
        expect(page.get_by_text("专家团 7", exact=True)).to_be_visible()
        assert len(writes) == 2
        permissions.remove("skills:manage")
        page.reload()
        page.wait_for_url(base_url.rstrip("/") + "/")
        expect(open_sync).not_to_be_visible()
        assert not unexpected and not errors, (unexpected, errors)
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:15173")
    verify(parser.parse_args().base_url)
    print("PASS catalog folder preview, auto refresh, frozen scope, conflict, publish and permissions")
