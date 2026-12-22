"""使用已保存的真实模型配置进行一次浏览器测试，测试账号和配置写入隔离组织。"""
import argparse
import json
from time import monotonic, sleep
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.secrets import decrypt_api_key
from app.core.security import hash_password
from app.models.entities import AuditLog, ModelConfig
from tests.conftest import environment

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--config-id", type=UUID, required=True)
parser.add_argument("--allow-model-error", action="store_true", help="诊断模式：允许记录真实上游失败，报告不会将其标为模型成功")
args = parser.parse_args()
artifacts = Path(__file__).resolve().parents[2] / "artifacts"
artifacts.mkdir(exist_ok=True)
report_path = artifacts / "live-model-report.json"
report = {"result": "running", "mode": "real_model_real_api_isolated_org", "source_config_id": str(args.config_id)}
report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
engine = create_engine(get_settings().migration_database_url, hide_parameters=True, connect_args={"connect_timeout": 5})
fixture = None
api = httpx.Client(base_url="http://127.0.0.1:18000/api/v1", trust_env=False, timeout=15,
                   headers={"Origin": "http://127.0.0.1:15173"})
try:
    with Session(engine) as db:
        source = db.get(ModelConfig, args.config_id)
        if source is None or not source.is_enabled or source.model_type != "chat":
            raise ValueError("需要一个已启用的对话模型配置")
        body = {field: getattr(source, field) for field in
                ("model_type", "provider", "base_url", "model_name", "temperature", "max_tokens", "context_window_tokens")}
        body.update(name="真实模型调用验收", is_enabled=True, is_default=False)
        if source.api_key_encrypted:
            body["api_key"] = decrypt_api_key(source.api_key_encrypted, source.org_id, source.id)
    password = "Live-check-" + uuid4().hex
    fixture = environment.__wrapped__(engine, password, hash_password(password))
    test_environment = next(fixture)
    account = test_environment.accounts["one_admin"]
    auth = api.post("/auth/login", json={"username": account.username, "password": password, "org_slug": account.org_slug})
    auth.raise_for_status()
    api.headers["Authorization"] = "Bearer " + auth.json()["access_token"]
    config = api.post("/model-configs", json=body)
    config.raise_for_status()
    body.pop("api_key", None)
    metadata = api.get("/model-configs")
    metadata.raise_for_status()
    timeout_seconds = metadata.json().get("test_timeout_seconds", 180)
    report.update(provider=body["provider"], model_name=body["model_name"], response_timeout_seconds=timeout_seconds)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 960})
        errors = []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on("pageerror", lambda error: errors.append(str(error)))
        # 在测试登录请求中注入本用例组织，避免落入默认工作台组织。
        def login_org(route):
            data = route.request.post_data_json
            data["org_slug"] = account.org_slug
            route.continue_(post_data=json.dumps(data))
        page.route("**/api/v1/auth/login", login_org)
        try:
            page.goto("http://127.0.0.1:15173")
            page.wait_for_load_state("networkidle")
            page.get_by_role("textbox", name="账号", exact=True).fill(account.username)
            page.get_by_role("textbox", name="密码", exact=True).fill(password)
            page.get_by_role("button", name="登录", exact=True).click()
            page.get_by_role("button", name="账号菜单", exact=True).click()
            page.get_by_role("menuitem", name="模型配置", exact=True).click()
            page.wait_for_load_state("networkidle")
            card = page.get_by_role("article", name=body["name"], exact=True)
            # 等待本次目标配置的测试流响应，避免将其他模型请求计入结果。
            with page.expect_response(lambda response: response.url.endswith(f"/model-configs/{config.json()['id']}/test-stream"),
                                      timeout=(timeout_seconds + 30) * 1000) as pending:
                card.get_by_role("button", name="测试", exact=True).click()
                report["pending_observed"] = page.locator(".model-test-pending").is_visible()
                if report["pending_observed"]:
                    expect(page.get_by_text(f"响应等待上限 {timeout_seconds:g} 秒。", exact=False)).to_be_visible()
                    page.screenshot(path=str(artifacts / "live-model-pending.png"), full_page=True)
            response = pending.value
            assert response.status == 200 and response.headers.get("content-type", "").startswith("text/event-stream")
            expect(page.locator(".model-test-success, .model-test-failure")).to_be_visible(timeout=(timeout_seconds + 30) * 1000)
            succeeded = page.locator(".model-test-success").is_visible()
            report.update(http_status=response.status, model_call_succeeded=succeeded)
            deadline = monotonic() + 5
            details = None
            while details is None:
                with Session(engine) as db:
                    log = db.scalar(select(AuditLog).where(AuditLog.resource_id == config.json()["id"], AuditLog.action == "model_config.test"))
                    details = log.details if log else None
                if details is None:
                    assert monotonic() < deadline, "流式测试未记录完成审计"
                    sleep(0.1)
            report["model_result"] = {"ok": succeeded, **details}
            if succeeded:
                report["model_result"]["reply"] = page.locator(".model-test-reply").inner_text()
                expect(page.get_by_text("对话调用成功", exact=True)).to_be_visible()
            else:
                report["model_error"] = page.locator(".model-test-failure").inner_text()
            if succeeded and body["provider"] == "ollama":
                expect(page.get_by_text("模型准备（含调度 / 加载）", exact=True)).to_be_visible()
                assert details["diagnostics"]["requested_context"] == config.json()["context_window_tokens"]
                report["timing_breakdown_verified"] = True
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(artifacts / ("live-model-success.png" if succeeded else "live-model-error.png")), full_page=True)
            assert not errors, errors
            report["checks"] = ["saved_config_copied_to_isolated_org", "real_provider_via_backend",
                                "browser_terminal_state", "no_page_errors", "completion_audited"]
            if report["pending_observed"]:
                report["checks"].append("timeout_display")
            if report.get("timing_breakdown_verified"):
                report["checks"].append("ollama_timing_breakdown")
            assert succeeded or args.allow_model_error, report.get("model_error")
        finally:
            browser.close()
    report["result"] = "passed" if report["model_call_succeeded"] else "model_error"
except Exception:
    report["result"] = "failed"
    raise
finally:
    api.close()
    try:
        if fixture:
            try:
                next(fixture)
            except StopIteration:
                pass
    finally:
        engine.dispose()
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=True))
