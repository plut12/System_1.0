"""模型库浏览器验收。默认连接真实 API/隔离组织；--ui-only 显式使用内存 API 替身。"""
import argparse
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from app.schemas import ModelConfigIn

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--ui-only", action="store_true", help="仅验证前端交互；不代表数据库/API 联调通过")
args = parser.parse_args()
artifacts = Path(__file__).resolve().parents[2] / "artifacts"
artifacts.mkdir(exist_ok=True)
report_path = artifacts / "model-library-report.json"
report = {"mode": "ui_only_with_api_stub" if args.ui_only else "real_api_isolated_org", "result": "running", "checks": []}
report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")


# 建立隔离组织、账号和模型配置，完成后只定向清理本用例数据。
@contextmanager
def real_environment():
    from sqlalchemy import create_engine
    from app.core.config import get_settings
    from app.core.security import hash_password
    from tests.conftest import environment
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True, connect_args={"connect_timeout": 5})
    password = "Browser-" + uuid4().hex
    fixture = environment.__wrapped__(engine, password, hash_password(password))
    env = next(fixture)
    try:
        yield env.accounts["one_admin"], password
    finally:
        try:
            next(fixture)
        except StopIteration:
            pass
        engine.dispose()


# 启动仅用于测试的本地模型服务，返回可控协议数据而非调用收费远程模型。
@contextmanager
def provider_stub():
    cancelled = Event()
    class Handler(BaseHTTPRequestHandler):
        # 关闭测试 HTTP 服务的默认访问输出，测试证据由显式记录与断言保留。
        def log_message(self, *args):
            pass

        # 返回受控模型探测响应，服务可连通与能生成正文分别验证。
        def do_GET(self):
            encoded = json.dumps({"cancelled": cancelled.is_set()} if self.path == "/cancelled" else {"models": []}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(encoded))); self.end_headers()
            self.wfile.write(encoded)

        # 解析本地测试请求并返回按场景控制的模型响应；不会请求真实远程模型。 场景：模型库、协议与测试弹窗。
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if data.get("stream") and data["model"] != "fail-model":
                self.send_response(200); self.send_header("Content-Type", "application/x-ndjson" if self.path.endswith("/api/chat") else "text/event-stream")
                self.end_headers()
                try:
                    if data["model"] == "slow-model":
                        cancelled.clear()
                        sleep(0.5)
                        for i in range(100):
                            self.wfile.write(json.dumps({"message": {"content": "部分输出" if i == 0 else ""}, "done": False}, ensure_ascii=False).encode() + b"\n")
                            self.wfile.flush(); sleep(0.1)
                    elif self.path.endswith("/api/chat"):
                        self.wfile.write(json.dumps({"message": {"content": "模型已就绪，可以开始工作。"}, "done": False}, ensure_ascii=False).encode() + b"\n")
                        self.wfile.flush(); sleep(0.25)
                        self.wfile.write(json.dumps({"message": {"content": ""}, "done": True,
                            "total_duration": 200_000_000, "load_duration": 20_000_000,
                            "prompt_eval_duration": 10_000_000, "eval_duration": 50_000_000, "eval_count": 3}).encode() + b"\n")
                    else:
                        event = {"choices": [{"delta": {"content": "模型已就绪，可以开始工作。"}}]}
                        self.wfile.write(b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n\n"); self.wfile.flush()
                        sleep(0.25); self.wfile.write(b"data: [DONE]\n\n")
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    if data["model"] == "slow-model":
                        cancelled.set()
                return
            status = 200
            scores = {"results": [{"index": 0, "relevance_score": 0.95}, {"index": 1, "relevance_score": 0.05}]}
            if data["model"] == "fail-model":
                status, result = 401, {"error": "synthetic-secret-error-body"}
            elif self.path.endswith("/api/embed"):
                result = {"embeddings": [[0.1, 0.2, 0.3]]}
            elif self.path.endswith("/embeddings"):
                result = {"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]}
            elif self.path.endswith("/rerank"):
                result = scores
            elif self.path.endswith("/api/chat"):
                result = {"message": {"content": json.dumps(scores) if "format" in data else "模型已就绪，可以开始工作。"},
                    "total_duration": 200_000_000, "load_duration": 20_000_000,
                    "prompt_eval_duration": 10_000_000, "eval_duration": 50_000_000, "eval_count": 3}
            else:
                result = {"choices": [{"message": {"content": "模型已就绪，可以开始工作。"}}]}
            encoded = json.dumps(result).encode()
            self.send_response(status); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded))); self.end_headers(); self.wfile.write(encoded)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


class UiApi:
    # 初始化受控前端 API 状态；该模拟对象不读写真实组织的模型配置。
    def __init__(self):
        self.rows, self.can_manage = {}, True

    # 按受控路由返回本用例场景数据，验证界面处理成功、空状态及错误。 场景：模型库、协议与测试弹窗。
    def handle(self, route):
        path = urlsplit(route.request.url).path.removeprefix("/api/v1")
        method = route.request.method
        status, result = 200, {}
        if path in ("/auth/refresh", "/auth/login"):
            result = {"access_token": "synthetic-browser-token"}
        elif path == "/auth/me":
            result = {"id": str(uuid4()), "membership_id": str(uuid4()), "username": "ui_verification", "display_name": "模型库验收账号",
                "org": {"id": str(uuid4()), "name": "验收工作空间"}, "permissions": ["chat:use", "files:read", "users:manage", "roles:manage", "logs:read", "stats:read", "system:read"] + (["models:manage"] if self.can_manage else [])}
        elif path == "/conversations":
            result = {"items": [], "total": 0, "page": 1, "page_size": 20}
        elif path == "/model-configs" and method == "GET":
            result = {"items": list(self.rows.values())}
        elif path == "/model-configs" and method == "POST" or path.startswith("/model-configs/") and method == "PATCH":
            body = ModelConfigIn(**route.request.post_data_json)
            model_id = path.rsplit("/", 1)[-1] if method == "PATCH" else str(uuid4())
            previous = self.rows.get(model_id, {})
            key = body.api_key.get_secret_value().strip() if body.api_key else ""
            result = {"id": model_id, **body.model_dump(exclude={"api_key", "clear_api_key"}),
                      "has_api_key": bool(key or previous.get("has_api_key") and not body.clear_api_key)}
            if body.is_default:
                for row in self.rows.values():
                    if row["model_type"] == body.model_type:
                        row["is_default"] = False
            self.rows[model_id] = result
            status = 201 if method == "POST" else 200
        elif path.endswith("/default"):
            row = self.rows[path.split("/")[-2]]
            for item in self.rows.values():
                if item["model_type"] == row["model_type"]:
                    item["is_default"] = False
            row["is_default"] = True
            result = row
        elif path.endswith("/test") or path.endswith("/test-stream"):
            row = self.rows[path.split("/")[-2]]
            if row["model_name"] == "fail-model":
                status, result = 502, {"error": {"code": "MODEL_AUTH_FAILED", "message": "模型服务认证失败，请检查 API Key"}}
            else:
                result = {"ok": True, "latency_ms": 27, "summary": {"chat": "对话调用成功", "embedding": "嵌入调用成功", "rerank": "重排序调用成功"}[row["model_type"]]}
                if row["model_type"] == "chat":
                    result["reply"] = "模型已就绪，可以开始工作。"
                    if row["provider"] == "ollama":
                        result["diagnostics"] = {"requested_context": row["context_window_tokens"], "prepare_ms": 20,
                            "prompt_eval_ms": 10, "generation_ms": 50, "other_ms": 120, "output_tokens": 3}
                elif row["model_type"] == "embedding":
                    result["dimensions"] = 3
                else:
                    result.update(results=[{"index": 0, "relevance_score": 0.95}, {"index": 1, "relevance_score": 0.05}], method="llm_scoring" if row["provider"] == "ollama" else "rerank_api")
        elif path.startswith("/model-configs/") and method == "DELETE":
            self.rows.pop(path.rsplit("/", 1)[-1]); result = {"ok": True}
        else:
            raise AssertionError("Unexpected frontend API request: " + method + " " + path)
        if path.endswith("/test-stream"):
            event = {"type": "result", "result": result} if status == 200 else {"type": "error", **result["error"]}
            route.fulfill(status=200, content_type="text/event-stream", body="data: " + json.dumps(event, ensure_ascii=False) + "\n\n")
        else:
            route.fulfill(status=status, json=result)


# 保存当前测试场景的浏览器截图，文件名与验收报告对应。
def screenshot(page, filename, modal=False):
    page.wait_for_load_state("networkidle")
    expect(page.locator(".n-message")).to_have_count(0, timeout=10000)
    page.evaluate("() => Promise.all(document.getAnimations().filter(a => a.effect?.getComputedTiming().iterations !== Infinity).map(a => a.finished.catch(() => {})))")
    if modal:
        expect(page.locator(".n-modal")).to_be_visible()
    page.screenshot(path=str(artifacts / filename), full_page=True)


# 按指定协议和场景执行完整界面交互，核对模型管理及测试流的真实状态。
def exercise(page, base, org_id=None):
    labels = {"chat": "对话模型", "embedding": "嵌入模型", "rerank": "重排序模型"}
    names = {"chat": "项目助手", "embedding": "文档向量", "rerank": "检索重排"}
    for purpose, label in labels.items():
        page.get_by_role("tab", name=label, exact=True).click()
        for provider in ("ollama", "api"):
            name = ("本地" if provider == "ollama" else "API ") + names[purpose]
            page.get_by_role("button", name="添加模型", exact=True).first.click()
            page.get_by_role("radio", name="Ollama" if provider == "ollama" else "API", exact=True).check()
            page.get_by_role("textbox", name="显示名称", exact=True).fill(name)
            page.get_by_role("textbox", name="模型名称", exact=True).fill("qwen3:8b" if purpose != "embedding" else "bge-m3:latest")
            page.get_by_role("textbox", name="Base URL", exact=True).fill(base + ("/v1" if provider == "api" else ""))
            if provider == "api":
                page.get_by_role("textbox", name="API Key", exact=True).fill("synthetic-browser-key")
            if purpose == "chat":
                page.get_by_label("Temperature", exact=True).fill("0.7")
                page.get_by_label("最大输出", exact=True).fill("3072")
                page.get_by_label("上下文容量", exact=True).fill("65536")
            page.get_by_role("button", name="保存", exact=True).click()
            card = page.get_by_role("article", name=name, exact=True)
            expect(card).to_be_visible()
            card.get_by_role("button", name=f"{name}的更多操作", exact=True).click()
            page.get_by_text("设为默认", exact=True).click()
            expect(card.get_by_text("默认", exact=True)).to_be_visible()
            card.get_by_role("button", name="测试", exact=True).click()
            expect(page.get_by_text({"chat": "对话调用成功", "embedding": "嵌入调用成功", "rerank": "重排序调用成功"}[purpose], exact=True)).to_be_visible()
            if purpose == "chat":
                if provider == "ollama":
                    expect(page.get_by_text("模型准备（含调度 / 加载）", exact=True)).to_be_visible()
                    expect(page.get_by_text("120 ms", exact=True)).to_be_visible()
                    expect(page.get_by_text("本次请求上下文", exact=False)).to_contain_text("65,536")
                    screenshot(page, "models-timing.png", modal=True)
                    report["checks"].append("ollama_timing_breakdown")
                else:
                    expect(page.locator(".model-test-timing")).to_have_count(0)
                    report["checks"].append("api_does_not_fabricate_timings")
            if purpose == "embedding":
                expect(page.get_by_text("返回向量维度", exact=False)).to_be_visible()
            page.get_by_role("button", name="关闭", exact=True).click()
            card.get_by_role("button", name="编辑", exact=True).click()
            expect(page.get_by_role("textbox", name="API Key", exact=True)).to_have_value("")
            if purpose == "chat":
                expect(page.get_by_label("Temperature", exact=True)).to_have_value("0.7")
                expect(page.get_by_label("最大输出", exact=True)).to_have_value("3072")
                expect(page.get_by_label("上下文容量", exact=True)).to_have_value("65536")
                page.get_by_label("上下文容量", exact=True).fill("262144")
            if provider == "api":
                expect(page.get_by_text("密钥已配置，不会回显", exact=True)).to_be_visible()
                if purpose == "chat":
                    screenshot(page, "models-editor.png", modal=True)
            page.get_by_role("textbox", name="显示名称", exact=True).fill(name)
            page.get_by_role("button", name="保存", exact=True).click()
            expect(card).to_be_visible()
            if purpose == "chat" and provider == "ollama":
                card.get_by_role("button", name="测试", exact=True).click()
                expect(page.get_by_text("对话调用成功", exact=True)).to_be_visible()
                expect(page.get_by_text("本次请求上下文", exact=False)).to_contain_text("262,144")
                page.get_by_role("button", name="关闭", exact=True).click()
                report["checks"].append("saved_context_edit_controls_next_request")
            report["checks"].append(purpose + "_" + provider + "_create_edit_default_test")
        expect(page.locator('.model-library-badges').get_by_text("默认", exact=True)).to_have_count(1)
        screenshot(page, "models-" + purpose + ".png")

    # 上游失败应保持在页面，不能被当成当前用户登录失效。
    page.get_by_role("tab", name="对话模型", exact=True).click()
    if not args.ui_only:
        page.get_by_role("button", name="添加模型", exact=True).first.click()
        page.get_by_role("textbox", name="显示名称", exact=True).fill("取消测试验收")
        page.get_by_role("textbox", name="模型名称", exact=True).fill("slow-model")
        page.get_by_role("textbox", name="Base URL", exact=True).fill(base)
        page.get_by_role("button", name="保存", exact=True).click()
        slow = page.get_by_role("article", name="取消测试验收", exact=True)
        for close_window in (False, True):
            slow.get_by_role("button", name="测试", exact=True).click()
            expect(page.get_by_text("部分输出", exact=True)).to_be_visible()
            expect(slow.get_by_role("button", name="测试", exact=True)).to_be_disabled()
            page.get_by_role("button", name="关闭" if close_window else "取消测试", exact=True).click()
            if not close_window:
                expect(page.get_by_text("本次测试已取消，已停止等待模型响应。", exact=True)).to_be_visible()
                page.get_by_role("button", name="关闭", exact=True).click()
            deadline = monotonic() + 5
            while not page.request.get(base + "/cancelled").json()["cancelled"]:
                assert monotonic() < deadline, "关闭测试后上游连接没有停止"
                sleep(0.1)
            expect(slow.get_by_role("button", name="测试", exact=True)).to_be_enabled()
        # 首段输出前关闭，再次调用应能正常开始，验证早期断开不会遗留测试租约。
        # 识别模型测试流响应，后续断言继续检查有效增量及真实终态。
        with page.expect_response(lambda response: response.url.endswith("/test-stream")) as early:
            slow.get_by_role("button", name="测试", exact=True).click()
        model_id = early.value.url.split("/")[-2]
        page.get_by_role("button", name="关闭", exact=True).click()
        expect(slow.get_by_role("button", name="测试", exact=True)).to_be_enabled()
        from app.integrations.cache import cache
        deadline = monotonic() + 5
        while cache.exists(f"hg:v1:model-test:{org_id}:{model_id}"):
            assert monotonic() < deadline, "首段输出前关闭后测试租约没有释放"
            sleep(0.05)
        slow.get_by_role("button", name="测试", exact=True).click()
        expect(page.get_by_text("部分输出", exact=True)).to_be_visible()
        page.get_by_role("button", name="取消测试", exact=True).click()
        page.get_by_role("button", name="关闭", exact=True).click()
        deadline = monotonic() + 5
        while not page.request.get(base + "/cancelled").json()["cancelled"]:
            assert monotonic() < deadline
            sleep(0.1)
        report["checks"].extend(["partial_output_visible", "cancel_closes_upstream", "close_dialog_cancels", "cancel_allows_new_test", "close_before_first_output"])
        slow.get_by_role("button", name="取消测试验收的更多操作", exact=True).click()
        page.get_by_text("删除模型", exact=True).click()
        page.get_by_role("dialog").get_by_role("button", name="删除", exact=True).click()
        expect(slow).to_have_count(0)
    page.get_by_role("button", name="添加模型", exact=True).first.click()
    page.get_by_role("radio", name="API", exact=True).check()
    page.get_by_role("textbox", name="显示名称", exact=True).fill("接口失败检查")
    page.get_by_role("textbox", name="模型名称", exact=True).fill("fail-model")
    page.get_by_role("textbox", name="Base URL", exact=True).fill(base + "/v1")
    page.get_by_role("button", name="保存", exact=True).click()
    failing = page.get_by_role("article", name="接口失败检查", exact=True)
    failing.get_by_role("button", name="测试", exact=True).click()
    expect(page.get_by_role("alert")).to_contain_text("模型服务认证失败")
    expect(page.get_by_role("heading", name="模型库", exact=True)).to_be_visible()
    page.get_by_role("button", name="关闭", exact=True).click()
    screenshot(page, "models-chat.png")
    failing.get_by_role("button", name="接口失败检查的更多操作", exact=True).click()
    page.get_by_text("删除模型", exact=True).click()
    page.get_by_role("dialog").get_by_role("button", name="删除", exact=True).click()
    expect(failing).to_have_count(0)
    report["checks"].extend(["upstream_failure_keeps_session", "delete_confirmation"])
    page.get_by_role("tab", name="对话模型", exact=True).focus()
    page.keyboard.press("ArrowRight")
    expect(page.get_by_role("tab", name="嵌入模型", exact=True)).to_have_attribute("aria-selected", "true")
    report["checks"].append("keyboard_tabs")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "models-mobile.png")
    page.get_by_role("button", name="添加模型", exact=True).first.click()
    expect(page.get_by_role("textbox", name="显示名称", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    screenshot(page, "models-mobile-editor.png", modal=True)
    save = page.get_by_role("button", name="保存", exact=True)
    save.scroll_into_view_if_needed(); expect(save).to_be_in_viewport()
    page.get_by_role("button", name="取消", exact=True).click()
    report["checks"].extend(["mobile_model_library", "mobile_editor", "save_reachable", "no_horizontal_overflow"])


try:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1680, "height": 1000})
            errors = []
            # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
            page.on("pageerror", lambda error: errors.append(str(error)))
            if args.ui_only:
                fake = UiApi(); page.route("**/api/v1/**", fake.handle)
                page.goto("http://127.0.0.1:15173"); page.wait_for_load_state("networkidle")
                page.get_by_role("button", name="账号菜单", exact=True).click()
                page.get_by_role("menuitem", name="模型配置", exact=True).click()
                expect(page.get_by_role("heading", name="模型库", exact=True)).to_be_visible()
                exercise(page, "http://127.0.0.1:11434")
                fake.can_manage = False
                page.reload(); page.wait_for_load_state("networkidle")
                expect(page.get_by_role("heading", name="今天，有什么工作要处理？", exact=True)).to_be_visible()
                report["checks"].append("permission_route_guard")
            else:
                with real_environment() as (account, password), provider_stub() as base:
                    # 在测试登录请求中注入本用例组织，避免落入默认工作台组织。
                    def login_org(route):
                        data = route.request.post_data_json
                        data["org_slug"] = account.org_slug
                        route.continue_(post_data=json.dumps(data))
                    page.route("**/api/v1/auth/login", login_org)
                    page.goto("http://127.0.0.1:15173"); page.wait_for_load_state("networkidle")
                    page.get_by_role("textbox", name="账号", exact=True).fill(account.username)
                    page.get_by_role("textbox", name="密码", exact=True).fill(password)
                    page.get_by_role("button", name="登录", exact=True).click()
                    page.get_by_role("button", name="账号菜单", exact=True).click()
                    page.get_by_role("menuitem", name="模型配置", exact=True).click()
                    expect(page.get_by_role("heading", name="模型库", exact=True)).to_be_visible()
                    exercise(page, base, account.org_id)
                    page.wait_for_load_state("networkidle")
            assert not errors, errors
            report["checks"].extend(["account_menu_entry", "no_page_errors"])
        finally:
            browser.close()
    report["result"] = "passed"
except Exception:
    report["result"] = "failed"
    raise
finally:
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True))
