"""用隔离组织和真实 API 验证浏览器中的学术写作模型选择能正确保存并用于项目。"""

import json
import time
from pathlib import Path
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from tests.legacy_experts import seed_academic_experts
from tests.conftest import environment


OUT = Path(__file__).resolve().parents[2] / "artifacts" / "academic-model-switch"
OUT.mkdir(exist_ok=True)
report = {"status": "running", "checks": [], "mode": "real_api_isolated_org"}


# 检查 HTTP 状态后解码响应，使服务端错误直接终止场景。
def checked(response):
    response.raise_for_status()
    return response.json()


# 准备隔离账号和模型，在浏览器验证学术项目切换模型与保存失败时的表现。
def main():
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
    password = "Model-switch-" + uuid4().hex
    fixture = environment.__wrapped__(engine, password, hash_password(password))
    env = next(fixture)
    api = httpx.Client(
        base_url="http://127.0.0.1:18000/api/v1",
        trust_env=False,
        timeout=20,
        headers={"Origin": "http://127.0.0.1:15173"},
    )
    try:
        account = env.accounts["one_admin"]
        with Session(engine) as db, db.begin():
            seed_academic_experts(db, account.org_id)
        token = checked(
            api.post(
                "/auth/login",
                json={
                    "username": account.username,
                    "password": password,
                    "org_slug": account.org_slug,
                },
            )
        )
        api.headers["Authorization"] = "Bearer " + token["access_token"]
        models = [
            checked(
                api.post(
                    "/model-configs",
                    json={
                        "name": f"模型切换验收 {index}",
                        "model_type": "chat",
                        "provider": "ollama",
                        "base_url": "http://127.0.0.1:19999",
                        "model_name": f"switch-fixture-{index}",
                        "max_tokens": 4096,
                        "is_default": index == 1,
                    },
                )
            )
            for index in (1, 2)
        ]
        templates = checked(api.get("/academic/templates"))["items"]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1500, "height": 1000})
            page.set_default_timeout(10000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:

                # 在登录请求中指定本轮验收创建的组织，随后继续原请求。
                def login_org(route):
                    body = route.request.post_data_json
                    body["org_slug"] = account.org_slug
                    route.continue_(post_data=json.dumps(body))

                page.route("**/api/v1/auth/login", login_org)
                page.goto("http://127.0.0.1:15173")
                page.wait_for_load_state("networkidle")
                page.get_by_role("textbox", name="账号", exact=True).fill(
                    account.username
                )
                page.get_by_role("textbox", name="密码", exact=True).fill(password)
                page.get_by_role("button", name="登录", exact=True).click()
                expect(page.locator(".app-shell")).to_be_visible()

                # 让选项刷新保持在请求途中，检查控件是否被短暂禁用。
                def delayed_options(route):
                    response = route.fetch()
                    time.sleep(0.8)
                    route.fulfill(response=response)

                page.route("**/api/v1/agents/manuscript/options?*", delayed_options)
                for key in [
                    "academic-paper",
                    "academic-proposal",
                    "academic-review",
                    "academic-grant",
                    "academic-revision",
                    "manuscript",
                    None,
                ]:
                    conversation = checked(
                        api.post(
                            "/conversations",
                            json={
                                "title": "模型切换验收",
                                "model_config_id": models[0]["id"],
                                **({"agent_key": key} if key else {}),
                            },
                        )
                    )
                    project = None
                    if key == "academic-paper":
                        template = next(
                            item for item in templates if item["task"] == "paper"
                        )
                        project = checked(
                            api.post(
                                "/academic/projects",
                                json={
                                    "conversation_id": conversation["id"],
                                    "agent_key": key,
                                    "template_version_id": template["version_id"],
                                    "title": "已有项目模型切换",
                                    "fields": {},
                                    "target_length": 6000,
                                },
                            )
                        )
                    chat_url = "http://127.0.0.1:15173/chat/" + conversation["id"]
                    page.goto(chat_url)
                    if key and key.startswith("academic-"):
                        expect(page.locator(".academic-conversation")).to_be_visible()
                    elif key:
                        expect(page.locator(".agent-chat")).to_be_visible()
                    draft = page.get_by_role("textbox", name="输入内容", exact=True)
                    expect(draft).to_be_enabled()
                    text = "保留研究题目和写作目标。\n" + "动态检索的机制与边界。" * 24
                    draft.fill(text)
                    select = page.locator(".composer-model-select")
                    expect(select).to_contain_text(models[0]["name"])
                    select.click()
                    menu = page.locator("#conversation-model-options")
                    expect(menu).to_be_visible()
                    # 刷新学术写作选项期间，此控件应保持可操作且不会关闭。
                    expect(select.locator("input")).to_be_enabled(timeout=250)
                    with page.expect_response(
                        lambda response: response.request.method == "PATCH"
                        and response.url.endswith("/model")
                    ) as saved:
                        menu.locator(".n-base-select-option").filter(
                            has_text=models[1]["name"]
                        ).click()
                    assert saved.value.ok
                    expect(select).to_contain_text(models[1]["name"])
                    expect(draft).to_have_value(text)
                    assert page.url == chat_url
                    assert (
                        checked(api.get("/conversations/" + conversation["id"]))[
                            "model_config_id"
                        ]
                        == models[1]["id"]
                    )
                    if project:
                        bound = checked(
                            api.get("/academic/conversations/" + conversation["id"])
                        )["project"]
                        assert bound["id"] == project["id"]
                        expect(
                            page.locator(".academic-chat-template-chip")
                        ).to_contain_text(template["name"])
                    page.reload()
                    expect(page.locator(".composer-model-select")).to_contain_text(
                        models[1]["name"]
                    )
                    expect(
                        page.get_by_role("textbox", name="输入内容", exact=True)
                    ).to_be_enabled()
                    report["checks"].append(
                        f"{key or 'ordinary-chat'}:slow_refresh_select_save_reload"
                    )

                # 保存失败时保留原先的模型和未发送的草稿。
                page.goto(
                    "http://127.0.0.1:15173/chat/"
                    + checked(
                        api.post(
                            "/conversations",
                            json={
                                "agent_key": "academic-paper",
                                "model_config_id": models[0]["id"],
                                "title": "失败恢复验收",
                            },
                        )
                    )["id"]
                )
                expect(page.locator(".academic-conversation")).to_be_visible()
                draft = page.get_by_role("textbox", name="输入内容", exact=True)
                expect(draft).to_be_enabled()
                draft.fill("保存失败时保留本段要求。")

                # 模拟模型选择保存时服务暂不可用，以验证失败后的界面状态。
                def failed_save(route):
                    route.fulfill(
                        status=503,
                        json={
                            "error": {
                                "code": "TEST_UNAVAILABLE",
                                "message": "验收：模型选择暂时保存失败",
                            }
                        },
                    )

                page.route("**/api/v1/conversations/*/model", failed_save)
                page.locator(".composer-model-select").click()
                page.locator(
                    "#conversation-model-options .n-base-select-option"
                ).filter(has_text=models[1]["name"]).click()
                expect(
                    page.locator(".n-message").filter(has_text="暂时保存失败")
                ).to_be_visible()
                expect(page.locator(".composer-model-select")).to_contain_text(
                    models[0]["name"]
                )
                expect(draft).to_have_value("保存失败时保留本段要求。")
                page.unroute("**/api/v1/conversations/*/model", failed_save)
                page.locator(".composer-model-select").click()
                page.locator(
                    "#conversation-model-options .n-base-select-option"
                ).filter(has_text=models[1]["name"]).click()
                expect(page.locator(".composer-model-select")).to_contain_text(
                    models[1]["name"]
                )
                page.screenshot(path=str(OUT / "model-switched.png"), full_page=True)
                report["checks"].append(
                    "failed_save_preserves_model_and_draft_retry_succeeds"
                )
                assert not errors, errors
                report.update(status="passed", page_errors=errors)
            except BaseException:
                page.screenshot(path=str(OUT / "failure.png"), full_page=True)
                raise
            finally:
                browser.close()
    finally:
        api.close()
        try:
            next(fixture)
        except StopIteration:
            pass
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except BaseException as error:
        report.update(
            status="failed", error_type=type(error).__name__, error=str(error)[:2500]
        )
        raise
    finally:
        (OUT / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(report, ensure_ascii=True))
