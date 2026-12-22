"""在浏览器中走通学术写作流程，使用受控模型验证 API、后台任务与导出文件的衔接。"""

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.agents import AgentRun
from tests.legacy_experts import seed_academic_experts
from tests.conftest import environment

OUT = (
    Path(__file__).resolve().parents[2]
    / "artifacts"
    / "academic-conversation-implementation"
)
OUT.mkdir(exist_ok=True)
report = {
    "mode": "real_browser_api_worker_postgres_minio_local_http_model",
    "status": "running",
    "checks": [],
}
requests = []
first_draft_seen = Event()
release_first_draft = Event()
invalid_citation_sent = Event()


# 依据写作请求中的材料和阶段生成相应的模型响应样本。
def sample(payload):
    if "passages" in payload:
        passage = payload["passages"][0]
        return {
            "items": [
                {
                    "passage_id": passage["id"],
                    "quote": passage["text"],
                    "finding": "循环载荷试验观察到焊接部位裂纹集中。",
                    "method": "循环载荷试验",
                    "limitation": "仅适用于指定海况与试验材料",
                    "theme": "疲劳与试验验证",
                }
            ],
            "gaps": [],
        }
    if "required_sections" in payload:
        return {
            "sections": [
                {
                    "id": section["id"],
                    "heading": section["heading"],
                    "purpose": "比较已有证据，说明适用条件与资料缺口。",
                }
                for section in payload["required_sections"]
            ],
            "gaps": ["当前综述仅基于本项目指定材料，覆盖有限。"],
        }
    if "section" in payload and "target_characters" in payload:
        section = payload["section"]
        cited = [payload["evidence"][0]["id"]] if payload["evidence"] else []
        text = "指定研究采用循环载荷试验，观察到焊接部位的疲劳裂纹集中。相关结论应结合试验材料与海况条件理解。"
        text += "[[evidence:" + cited[0] + "]]" if cited else "该部分尚需补充证据。"
        return {
            "id": section["id"],
            "heading": section["heading"],
            "blocks": [{"type": "paragraph", "text": text}],
            "evidence_ids": cited,
            "locked": False,
        }
    if "section" in payload:
        return {
            "findings": [
                {
                    "section_id": payload["section"]["id"],
                    "severity": "warning",
                    "message": "单篇资料不能代表完整研究领域，请继续补充文献。",
                    "evidence_id": None,
                }
            ],
            "summary": "已检查本节原文引用与范围，仍需人工核对。",
        }
    return {
        "themes": ["循环载荷与疲劳验证"],
        "agreements": ["指定材料说明焊接部位的裂纹集中"],
        "disagreements": [],
        "gaps": ["资料量有限，未进行系统检索。"],
    }


class Provider(BaseHTTPRequestHandler):
    # 屏蔽测试 HTTP 服务的默认访问日志。
    def log_message(self, *_):
        pass

    # 接收并记录写作模型请求，按输入阶段向浏览器场景返回样本结果。
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        requests.append(
            {
                "schema": body.get("format"),
                "instruction": body["messages"][0]["content"],
                "repair": len(body["messages"]) > 2,
            }
        )
        payload = json.loads(body["messages"][1]["content"])
        if "target_characters" in payload and not first_draft_seen.is_set():
            first_draft_seen.set()
            release_first_draft.wait(timeout=20)
            self.send_response(503)
            self.end_headers()
            return
        value = sample(payload)
        if "target_characters" in payload and not invalid_citation_sent.is_set():
            invalid_citation_sent.set()
            value["blocks"][0]["text"] += "[[evidence:UUID]]"
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        time.sleep(0.1)
        try:
            self.wfile.write(
                (
                    json.dumps(
                        {
                            "message": {
                                "content": json.dumps(value, ensure_ascii=False)
                            },
                            "done": True,
                            "done_reason": "stop",
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                ).encode()
            )
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


# 检查 HTTP 状态后返回 JSON，避免用错误响应准备测试数据。
def checked(response):
    response.raise_for_status()
    return response.json()


server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
Thread(target=server.serve_forever, daemon=True).start()
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = "Academic-browser-" + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(
    base_url="http://127.0.0.1:18000/api/v1",
    trust_env=False,
    timeout=20,
    headers={"Origin": "http://127.0.0.1:15173"},
)
env = None
try:
    env = next(fixture)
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
    checked(
        api.post(
            "/model-configs",
            json={
                "name": "学术浏览器验收模型",
                "model_type": "chat",
                "provider": "ollama",
                "base_url": f"http://127.0.0.1:{server.server_port}",
                "model_name": "academic-fixture",
                "max_tokens": 4096,
                "is_default": True,
            },
        )
    )
    assert checked(api.get("/academic/options"))["worker_online"]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(
            viewport={"width": 1500, "height": 1060},
            reduced_motion="reduce",
            accept_downloads=True,
        )
        page.set_default_timeout(15000)
        try:
            errors, streams = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "response",
                lambda response: streams.append(response.url)
                if "/events?" in response.url
                else None,
            )

            # 将登录请求绑定到本次写作验收的组织。
            def login_org(route):
                body = route.request.post_data_json
                body["org_slug"] = account.org_slug
                route.continue_(post_data=json.dumps(body))

            page.route("**/api/v1/auth/login", login_org)
            page.goto("http://127.0.0.1:15173")
            page.wait_for_load_state("networkidle")
            page.get_by_role("textbox", name="账号", exact=True).fill(account.username)
            page.get_by_role("textbox", name="密码", exact=True).fill(password)
            page.get_by_role("button", name="登录", exact=True).click()
            expect(page.locator(".app-shell")).to_be_visible()
            expect(
                page.locator(".desktop-sidebar").get_by_role(
                    "link", name="学术创作", exact=True
                )
            ).to_have_count(0)

            # 通过添加资料菜单打开专家选择入口，在页面中绑定测试专家。
            def select_expert(name):
                page.get_by_role("button", name="添加资料", exact=True).click()
                page.get_by_role("menuitem", name="选择专家", exact=True).click()
                page.get_by_role("option", name="召唤" + name, exact=True).click()
                expect(page).to_have_url(__import__("re").compile(r"/chat/[0-9a-f-]+$"))
                expect(page.locator(".academic-chat-welcome")).to_be_visible()

            prompt = "请根据指定材料梳理循环载荷下海洋结构疲劳的证据和适用条件，明确资料范围。"
            for name, count in [
                ("开题与研究方案", 4),
                ("期刊论文", 1),
                ("基金申请", 1),
                ("修改润色", 1),
                ("文献综述", 1),
            ]:
                page.goto("http://127.0.0.1:15173/")
                page.get_by_role("textbox", name="输入内容", exact=True).fill(prompt)
                select_expert(name)
                expect(
                    page.get_by_role("textbox", name="输入内容", exact=True)
                ).to_have_value(prompt)
                expect(page.locator(".academic-chat-template-card")).to_have_count(
                    count
                )
            assert len(requests) == 0
            conversation_id = page.url.rsplit("/", 1)[-1]
            chat_url = page.url
            page.locator(".academic-chat-template-card").filter(
                has_text="指定文献主题综述"
            ).click()
            expect(page.locator(".academic-chat-template-chip")).to_contain_text(
                "指定文献主题综述"
            )
            assert page.url == chat_url and len(requests) == 0
            page.screenshot(
                path=str(OUT / "chat-templates-desktop.png"), full_page=True
            )
            report["checks"].append(
                "no_academic_sidebar_five_experts_eight_templates_chat_entry_draft_model_retained_no_automatic_model_call"
            )
            page.get_by_role("button", name="原文资料", exact=False).click()
            page.get_by_role("textbox", name="资料题名", exact=True).fill(
                "循环载荷下的海洋结构疲劳试验"
            )
            page.get_by_role("textbox", name="资料原文", exact=True).fill(
                "本研究采用循环载荷试验分析海洋结构疲劳。观察到疲劳裂纹在焊接部位集中，结论仅适用于指定材料与海况。"
            )
            page.get_by_role("button", name="加入待发送资料", exact=True).click()
            page.locator(".composer-submit").click()
            page.get_by_role("textbox", name="稿件题目", exact=True).fill(
                "海洋结构疲劳研究综述 · 会话验收"
            )
            page.get_by_role("textbox", name="文献范围与纳入标准", exact=True).fill(
                "基于指定的试验材料进行主题综述，不声称系统检索或覆盖整个领域。"
            )
            page.get_by_role("button", name="保存并发送", exact=True).click()
            expect(
                page.get_by_role("button", name="确认提纲并开始撰写", exact=True)
            ).to_be_enabled(timeout=90000)
            assert page.url == chat_url
            expect(page.locator(".academic-chat-message.user")).to_have_count(1)
            expect(page.locator(".academic-chat-message.user").first).to_contain_text(
                prompt
            )
            current = checked(api.get("/academic/conversations/" + conversation_id))[
                "project"
            ]
            ident = current["id"]
            assert current["conversation_id"] == conversation_id
            page.get_by_role("button", name="确认提纲并开始撰写", exact=True).click()
            outline_card = page.get_by_role("region", name="提纲确认")
            expect(outline_card.get_by_role("status")).to_be_visible()
            assert first_draft_seen.wait(timeout=15)
            release_first_draft.set()
            expect(outline_card.get_by_role("alert")).to_contain_text("正文撰写未完成", timeout=30000)
            failed = checked(api.get("/academic/projects/" + ident))
            assert failed["outline_confirmed"] and failed["run"]["status"] == "failed"
            page.reload()
            resume = outline_card.get_by_role("button", name="继续撰写正文", exact=True)
            expect(resume).to_be_enabled()
            with page.expect_response(lambda response: response.url.endswith("/" + failed["run"]["run_id"] + "/retry")):
                resume.click()
            expect(
                page.get_by_role("button", name="接受此版本并导出", exact=True)
            ).to_be_enabled(timeout=150000)
            composed = checked(api.get("/academic/projects/" + ident))
            assert composed["run"]["run_id"] == failed["run"]["run_id"]
            assert composed["outline_revision"] == failed["outline_revision"]
            assert any(request["repair"] for request in requests)
            report["checks"].append("compose_failure_visible_and_same_run_resumed_after_reload")
            expect(page.locator(".academic-chat-message.user")).to_have_count(2)
            expect(page.locator(".academic-chat-section")).to_have_count(6)
            page.locator(".academic-chat-section summary").first.click()
            page.locator(".academic-citation").first.click()
            expect(
                page.locator(".academic-evidence-selected blockquote")
            ).to_contain_text("循环载荷试验")
            page.screenshot(path=str(OUT / "chat-evidence-desktop.png"), full_page=True)
            page.get_by_role("button", name="close", exact=True).click()
            report["checks"].append(
                "real_messages_material_outline_confirmation_section_generation_sse_quote_navigation_same_conversation"
            )

            # 后续补充文本作为实际对话轮次持久保存，并进入固定的执行指令。
            page.locator(".academic-chat-rewrite-target").click()
            page.locator(".n-base-select-option").filter(
                has_text="修改：问题、范围与资料来源"
            ).click()
            followup = "请仅修订所选章节，进一步说明材料覆盖范围有限，不夸大结论。"
            page.get_by_role("textbox", name="输入内容", exact=True).fill(followup)
            page.locator(".composer-submit").click()
            expect(
                page.get_by_role("button", name="接受此版本并导出", exact=True)
            ).to_be_enabled(timeout=150000)
            current = checked(api.get("/academic/projects/" + ident))
            assert current["run"]["status"] == "completed"
            history = checked(api.get(f"/conversations/{conversation_id}/messages"))
            assert history["total"] == 6 and history["items"][4]["content"] == followup
            report["checks"].append(
                "followup_targeted_rewrite_durable_user_and_assistant_turns"
            )

            page.locator(".academic-chat-section").first.get_by_role(
                "button", name="编辑与锁定章节", exact=True
            ).click()
            original = page.get_by_role(
                "textbox", name="正文段落 1", exact=True
            ).input_value()
            page.get_by_role("textbox", name="正文段落 1", exact=True).fill(
                "用户补充：需要结合试验边界。" + original
            )
            page.locator(".academic-section-editor input[type=checkbox]").check()
            page.get_by_role("button", name="保存为新版本", exact=False).click()
            expect(page.locator(".academic-section-editor")).not_to_be_visible()
            expect(page.locator(".academic-chat-section").first).to_contain_text(
                "已锁定"
            )
            page.locator(".academic-chat-section").first.get_by_role(
                "button", name="编辑与锁定章节", exact=True
            ).click()
            page.get_by_role("textbox", name="正文段落 1", exact=True).fill(
                "此编辑尚未提交，请保留。"
            )
            current = checked(api.get("/academic/projects/" + ident))
            section = current["document"]["sections"][0]
            section["blocks"][0]["text"] = "另一个窗口保存的正文。" + original
            checked(
                api.patch(
                    f"/academic/projects/{ident}/sections/{section['id']}",
                    json={
                        "expected_revision": current["revision"],
                        "document_revision": current["document_revision"],
                        "section": section,
                    },
                )
            )
            expect(
                page.get_by_role("textbox", name="正文段落 1", exact=True)
            ).to_have_value("此编辑尚未提交，请保留。")
            page.get_by_role("button", name="保存为新版本", exact=False).click()
            expect(
                page.locator(".n-message").filter(has_text="项目已更新")
            ).to_be_visible()
            assert checked(api.get("/academic/projects/" + ident))["document"][
                "sections"
            ][0]["blocks"][0]["text"].startswith("另一个窗口")
            page.locator(".academic-section-editor").get_by_role(
                "button", name="取消", exact=True
            ).click()
            page.get_by_role("button", name="刷新写作会话", exact=True).click()
            report["checks"].append(
                "section_edit_lock_and_stale_write_rejection_preserve_unsaved_local_edit"
            )
            page.get_by_role("button", name="资料与稿件", exact=False).click()
            page.get_by_role("button", name="查看此版本", exact=True).last.click()
            expect(
                page.locator(".n-modal").get_by_role(
                    "heading", name="海洋结构疲劳研究综述 · 会话验收", exact=True
                )
            ).to_be_visible()
            page.locator(".n-modal").get_by_role("button", name="close", exact=True).click()
            page.locator(".n-drawer").get_by_role("button", name="close", exact=True).click()
            page.get_by_role("button", name="接受此版本并导出", exact=True).click()
            expect(
                page.locator(".academic-chat-downloads .artifact-card")
            ).to_have_count(5, timeout=90000)
            for extension in ("docx", "pdf", "csv", "bib", "ris"):
                with page.expect_download() as downloaded:
                    page.locator(".academic-chat-downloads").get_by_role(
                        "button",
                        name=__import__("re").compile(
                            r"\." + extension + r"$", __import__("re").I
                        ),
                    ).click()
                downloaded.value.save_as(str(OUT / ("browser-document." + extension)))
            assert (OUT / "browser-document.docx").read_bytes().startswith(b"PK")
            assert (OUT / "browser-document.pdf").read_bytes().startswith(b"%PDF")
            assert "原文" in (OUT / "browser-document.csv").read_text("utf-8-sig")
            report["checks"].append(
                "history_version_view_exact_acceptance_five_authenticated_exports"
            )
            page.reload()
            expect(
                page.locator(".academic-chat-downloads .artifact-card")
            ).to_have_count(5)
            expect(page.locator(".academic-chat-message.user")).to_have_count(4)
            page.goto(f"http://127.0.0.1:15173/academic-writing/projects/{ident}")
            expect(page).to_have_url(chat_url)
            expect(
                page.locator(".academic-chat-downloads .artifact-card")
            ).to_have_count(5)
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(250)
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            ), "mobile horizontal overflow"
            page.screenshot(path=str(OUT / "chat-mobile.png"), full_page=True)
            report["checks"].append(
                "refresh_history_exports_legacy_project_redirect_mobile_no_horizontal_overflow"
            )
            page.set_viewport_size({"width": 1500, "height": 1060})
            skills = checked(api.get("/admin/skills?page_size=100"))["items"]
            custom = checked(
                api.post(
                    "/admin/agents",
                    json={
                        "key": "custom-academic-browser",
                        "name": "专项开题会话专家",
                        "executor_key": "academic_proposal",
                        "is_enabled": True,
                        "instructions": "专项事实边界写作指导",
                        "skill_ids": [
                            item["id"]
                            for item in skills
                            if item["key"].startswith("academic-")
                        ],
                    },
                )
            )
            page.goto("http://127.0.0.1:15173/")
            select_expert(custom["name"])
            expect(page.locator(".academic-chat-template-card")).to_have_count(4)
            assert (
                checked(api.get("/conversations/" + page.url.rsplit("/", 1)[-1]))[
                    "agent_key"
                ]
                == custom["key"]
            )
            report["checks"].append("custom_academic_executor_uses_same_chat_templates")
            page.goto("http://127.0.0.1:15173/agents")
            page.get_by_role("button", name="查看基金申请专家", exact=True).click()
            page.get_by_role("button", name="召唤专家", exact=True).click()
            expect(page).to_have_url("http://127.0.0.1:15173/")
            expect(page.get_by_role("group", name="当前专家", exact=True)).to_contain_text("基金申请")
            page.get_by_role("textbox", name="输入内容", exact=True).fill("准备一份科研基金申请书草稿")
            page.get_by_role("button", name="运行专家", exact=True).click()
            expect(page).to_have_url(__import__("re").compile(r"/chat/[0-9a-f-]+$"))
            expect(page.locator(".academic-chat-template-card")).to_have_count(1)
            expect(page.locator(".academic-chat-template-card")).to_contain_text(
                "科研基金申请书草稿"
            )
            report["checks"].append("catalog_summon_stages_expert_then_opens_chat_template_composer")
            assert streams and not errors, errors
            assert any("文献证据提取" in request["instruction"] for request in requests)
            assert any("学术章节撰写" in request["instruction"] for request in requests)
            assert any("学术证据审校" in request["instruction"] for request in requests)
            report.update(
                status="passed",
                page_errors=errors,
                model_calls=len(requests),
                stream_connections=len(streams),
            )
        except BaseException:
            page.screenshot(path=str(OUT / "failure.png"), full_page=True)
            raise
        browser.close()
except BaseException as error:
    if "page" in globals():
        try:
            page.screenshot(path=str(OUT / "failure.png"), full_page=True)
        except Exception:
            pass
    if "conversation_id" in globals():
        try:
            state = checked(api.get("/academic/conversations/" + str(conversation_id)))[
                "project"
            ]
            if state:
                ident = state["id"]
                report["failure_run"] = state.get("run")
        except Exception:
            pass
    if "ident" in globals():
        try:
            current = checked(api.get("/academic/projects/" + str(ident)))
            report["failure_run"] = current.get("run")
        except Exception:
            pass
    report["model_calls"] = len(requests)
    report.update(
        status="failed", error_type=type(error).__name__, error=str(error)[:2500]
    )
    raise
finally:
    (OUT / "browser-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if env:
        with Session(engine) as db:
            active = list(
                db.scalars(
                    select(AgentRun.id).where(
                        AgentRun.org_id.in_(env.org_ids),
                        AgentRun.status.in_(["queued", "running"]),
                    )
                )
            )
        for ident in active:
            api.post("/agents/runs/" + str(ident) + "/cancel")
        time.sleep(1)
        try:
            next(fixture)
        except StopIteration:
            pass
    api.close()
    server.shutdown()
    server.server_close()
    engine.dispose()
    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "failure_run"},
            ensure_ascii=True,
        )
    )
