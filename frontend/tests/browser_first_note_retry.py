"""独立实例浏览器实测首条备忘失败、重试及服务端持久化。凭据来自显式提供的隔离环境文件。"""
import argparse
import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from dotenv import dotenv_values
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, text


def ids_for(engine, member):
    with engine.connect() as db:
        return {str(row[0]) for row in db.execute(text("select id from conversations where owner_id=:member"), {"member": member})}


def check_round(browser, base, api, engine, member, session, number, scenario, baseline, evidence):
    before = ids_for(engine, member)
    context = browser.new_context(viewport={"width": 1440, "height": 1000}, reduced_motion="reduce", storage_state=session)
    page = context.new_page()
    page.set_default_timeout(12000)
    page.goto(base + "/")
    expect(page.locator(".app-shell")).to_be_visible()
    page.wait_for_load_state("networkidle")
    box = page.locator("#chat-input")
    note = f"隔离备忘 QA09 {number} {uuid4().hex[:10]}"
    expect(box).to_be_editable()
    save = page.get_by_role("button", name="保存想法", exact=True)
    if not save.count():
        # Naive UI 提供模型清除按钮，按实际界面的悬停操作显示。
        picker = page.locator(".composer-model-select")
        picker.hover()
        picker.locator(".n-base-clear").click()
    box.fill(note)
    expect(save).to_be_enabled()
    creates, posts, late, held, list_failures = [], [], [], [], []
    page.on("request", lambda req: creates.append(req.post_data_json) if req.method == "POST" and urlsplit(req.url).path == "/api/v1/conversations" else None)
    def list_conversations(route):
        if route.request.method == "GET" and creates and scenario == "list_get_503" and not list_failures:
            list_failures.append(route.request.url)
            route.fulfill(status=503, json={"error": {"code": "QA_UNAVAILABLE", "message": "本轮侧栏列表暂不可用"}})
        else:
            route.continue_()
    page.route(re.compile(r"/api/v1/conversations(?:\?|$)"), list_conversations)
    def submit(route):
        req = route.request
        if req.method != "POST":
            route.continue_()
            return
        posts.append({"conversation": urlsplit(req.url).path.split("/")[-2], "body": req.post_data_json})
        if len(posts) == 1:
            if scenario == "response_lost":
                response = route.fetch()
                assert response.ok, (response.status, response.text()[:100])
                late.append(response.status)
            route.fulfill(status=503, json={"error": {"code": "QA_UNAVAILABLE", "message": "首次保存未收到成功回执"}})
        elif scenario == "response_lost" and len(posts) == 2:
            held.append(route)
        else:
            route.continue_()
    page.route(re.compile(r"/api/v1/conversations/[^/?]+/messages(?:\?|$)"), submit)
    save.click()
    expect(page.get_by_text("首次保存未收到成功回执", exact=True)).to_be_visible()
    expect(box).to_have_value(note)
    assert len(posts) == len(creates) == 1
    original_id = posts[0]["conversation"]
    after_failure_path = urlsplit(page.url).path
    assert after_failure_path == ("/" if baseline else f"/chat/{original_id}"), after_failure_path
    if not baseline and evidence and scenario == "first_post_503":
        page.screenshot(path=evidence / f"qa09-retained-{number}.png")
    if not baseline:
        page.reload(wait_until="networkidle")
        expect(box).to_have_value(note)
    expect(save).to_be_enabled()
    next_draft = ""
    if scenario == "response_lost":
        save.evaluate("(button) => { button.click(); button.click(); }")
        deadline = time.monotonic() + 8
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert len(held) == 1
        expect(box).to_be_editable()
        next_draft = f"下一份草稿 {uuid4().hex[:10]}"
        box.fill(next_draft)
        held[0].continue_()
    else:
        save.click()
    expect(page.get_by_text("内容与附件已保存到会话", exact=True)).to_be_visible()
    expect(page.locator(".user-message-text").filter(has_text=note)).to_be_visible()
    expect(box).to_have_value(next_draft)
    page.wait_for_url(re.compile(r"/chat/[^/]+$"))
    page.reload(wait_until="networkidle")
    expect(page.locator(".user-message-text").filter(has_text=note)).to_be_visible()
    expect(box).to_have_value(next_draft)
    if scenario == "list_get_503":
        assert len(list_failures) == 1
    assert len(creates) == (2 if baseline else 1) and len(posts) == 2, (creates, posts)
    request_ids = [p["body"].get("client_request_id") for p in posts]
    if not baseline:
        assert request_ids[0] and request_ids[0] == request_ids[1]
    assert all(p["body"]["content"] == note for p in posts)
    new_ids = ids_for(engine, member) - before
    assert new_ids == {p["conversation"] for p in posts}, new_ids
    api_counts, db_counts = [], []
    for ident in dict.fromkeys(p["conversation"] for p in posts):
        data = api.get(f"/conversations/{ident}/messages").raise_for_status().json()["items"]
        api_counts.append(len(data))
        if data:
            assert [m["content"] for m in data] == [note]
        with engine.connect() as db:
            persisted = db.execute(text("select content from messages where conversation_id=:conversation"), {"conversation": ident}).scalars().all()
        assert persisted == [m["content"] for m in data]
        db_counts.append(len(persisted))
    assert db_counts == ([0, 1] if baseline else [1]), db_counts
    result = {"round": number, "scenario": scenario, "note": note, "failed_at": after_failure_path,
              "failure_preserved_original_text": True, "draft_reloaded_before_retry": not baseline,
              "create_requests": len(creates), "post_conversation_ids": [p["conversation"] for p in posts],
              "save_request_ids": request_ids,
              "database_conversations_created": len(new_ids), "history_counts": api_counts, "postgres_counts": db_counts,
              "history_and_postgres_content_match": True, "after_refresh_route": urlsplit(page.url).path,
              "real_first_write_status_before_substituted_503": late[0] if late else None,
              "list_get_503_count": len(list_failures),
              "next_draft_preserved_after_retry_and_reload": True if next_draft else None}
    session = context.storage_state()
    context.close()
    return result, session


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--isolated-env", required=True, type=Path)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--storage-state", type=Path, help="可选，独占的本地隔离浏览器登录态")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    assert urlsplit(args.base_url).hostname == urlsplit(args.api_url).hostname == "127.0.0.1"
    settings = dotenv_values(args.isolated_env)
    dsn = settings["MIGRATION_DATABASE_URL"]
    assert urlsplit(dsn).hostname == "127.0.0.1" and urlsplit(dsn).port == 29432
    password = settings["BOOTSTRAP_ADMIN_PASSWORD"]
    engine = create_engine(dsn)
    stage = "before" if args.baseline else "fixed"
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url=args.api_url + "/api/v1", headers={"Origin": args.base_url}, trust_env=False) as api:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            login_context = browser.new_context(storage_state=args.storage_state)
            login_page = login_context.new_page()
            if args.storage_state:
                with login_page.expect_response(lambda res: urlsplit(res.url).path == "/api/v1/auth/refresh" and res.ok) as authenticated:
                    login_page.goto(args.base_url + "/")
            else:
                login_page.goto(args.base_url + "/login")
                login_page.get_by_role("textbox", name="账号", exact=True).fill("admin")
                login_page.get_by_role("textbox", name="密码", exact=True).fill(password)
                with login_page.expect_response(lambda res: urlsplit(res.url).path == "/api/v1/auth/login") as authenticated:
                    login_page.get_by_role("button", name="登录", exact=True).click()
            assert authenticated.value.ok, authenticated.value.status
            expect(login_page.locator(".app-shell")).to_be_visible()
            api.headers["Authorization"] = "Bearer " + authenticated.value.json()["access_token"]
            member = api.get("/auth/me").raise_for_status().json()["membership_id"]
            session = login_context.storage_state()
            login_context.close()
            report = {"browser": browser.version, "stage": stage, "mode": "isolated Chromium, FastAPI, PostgreSQL; first message response injected 503",
                      "rounds": []}
            for number in (1, 2):
                for scenario in (["first_post_503"] if args.baseline else ["first_post_503", "response_lost", "list_get_503"]):
                    result, session = check_round(browser, args.base_url, api, engine, member, session, number, scenario, args.baseline, args.evidence)
                    report["rounds"].append(result)
                    print(f"QA-09 {stage} round {number} {scenario} passed", flush=True)
            browser.close()
    engine.dispose()
    if args.evidence:
        (args.evidence / f"qa09-{stage}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"QA-09 {stage}: {len(report['rounds'])} cases passed")
