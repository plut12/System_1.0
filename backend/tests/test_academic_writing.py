"""用受控模型和真实存储验证写作流程，从证据与大纲确认到分节和版本化导出。"""

import asyncio
import io
import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from docx import Document
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models.academic import WritingEvidence
from tests.legacy_experts import seed_academic_experts
from app.workers.agent_worker import process_one
from tests.test_chat_runs import configured, mocked
from tests.test_manuscript_agent import dispatcher as dispatcher_fixture
from tests.test_model_stream import ByteStream


# 复用写作工作进程的调度夹具。
@pytest.fixture(name="dispatcher")
def academic_dispatcher():
    yield from dispatcher_fixture.__wrapped__()


# 准备模型、组织模板和写作项目，供后续阶段共用。
def setup(
    environment, owner_engine, protocol="ollama", template="literature-narrative"
):
    admin, member, model, _ = configured(environment, protocol)
    with Session(owner_engine) as db, db.begin():
        seed_academic_experts(db, environment.org_ids[0])
    response = member.get("/api/v1/academic/templates")
    assert response.status_code == 200, response.text
    chosen = next(row for row in response.json()["items"] if row["key"] == template)
    response = member.post(
        "/api/v1/academic/projects",
        json={
            "template_version_id": chosen["version_id"],
            "title": "海洋结构疲劳研究",
            "fields": {
                field["key"]: "真实材料与研究问题"
                for field in chosen["fields"]
                if field["required"]
            },
        },
    )
    assert response.status_code == 201, response.text
    return admin, member, model, response.json(), chosen


# 获取指定项目详情并检查接口成功返回。
def detail(client, project):
    response = client.get("/api/v1/academic/projects/" + project["id"])
    assert response.status_code == 200, response.text
    return response.json()


# 按项目当前修订号添加带书目信息的测试材料。
def add_material(client, project, *, file=False):
    value = {
        "expected_revision": project["revision"],
        "title": "海洋结构疲劳试验研究",
        "authors": "测试作者",
        "year": "2025",
        "doi": "10.1234/test-fatigue",
        "evidence_level": "fulltext",
    }
    source = "研究采用循环载荷试验分析海洋结构疲劳。结果表明疲劳裂纹在焊接接头处集中，适用范围限于所测试材料。"
    if file:
        uploaded = client.post(
            "/api/v1/files",
            files={"file": ("paper.txt", source.encode("utf-8"), "text/plain")},
        )
        assert uploaded.status_code == 201, uploaded.text
        value["file_id"] = uploaded.json()["id"]
    else:
        value["text"] = source
    response = client.post(
        f"/api/v1/academic/projects/{project['id']}/sources", json=value
    )
    assert response.status_code == 201, response.text
    return response.json()


# 安装可控写作模型，记录各阶段调用供工作流断言使用。
def provider(monkeypatch, calls, *, bad_quote=False, fail_section=None):
    # 解析模型收到的消息并按本次请求的写作阶段返回结果。
    def handler(request):
        body = json.loads(request.content)
        payload = json.loads(body["messages"][1]["content"])
        calls.append(payload)
        if "passages" in payload:
            passage = payload["passages"][0]
            value = {
                "items": [
                    {
                        "passage_id": passage["id"],
                        "quote": "这不是原文中的任何一句内容"
                        if bad_quote
                        else passage["text"],
                        "finding": "裂纹在焊接接头集中。",
                        "method": "循环载荷试验",
                        "limitation": "材料范围有限",
                        "theme": "疲劳验证",
                    }
                ],
                "gaps": [],
            }
        elif "required_sections" in payload:
            value = {
                "sections": [
                    {**section, "purpose": "围绕该章问题组织已有证据"}
                    for section in payload["required_sections"]
                ],
                "gaps": [],
            }
            for section in value["sections"]:
                section.pop("required", None)
        elif "section" in payload and "target_characters" in payload:
            section = payload["section"]
            cited = [payload["evidence"][0]["id"]] if payload["evidence"] else []
            content = "依据指定材料，相关结论仍需结合适用条件核对。" + (
                "[[evidence:" + cited[0] + "]]"
                if cited
                else "缺少外部文献，研究现状待补充。"
            )
            value = {
                "id": section["id"],
                "heading": section["heading"],
                "blocks": [{"type": "paragraph", "text": content}],
                "evidence_ids": cited,
                "locked": False,
            }
            if section["id"] == fail_section:
                return httpx.Response(401)
        elif "section" in payload:
            value = {"findings": [], "summary": "已检查引用原文，仍需人工核对。"}
        else:
            value = {
                "themes": ["循环载荷与疲劳验证"],
                "agreements": ["指定材料说明裂纹集中现象"],
                "disagreements": [],
                "gaps": ["当前仅一篇资料，覆盖有限"],
            }
        output = json.dumps(value, ensure_ascii=False)
        if request.url.path.endswith("/api/chat"):
            raw = (
                json.dumps(
                    {
                        "message": {"content": output},
                        "done": True,
                        "done_reason": "stop",
                    },
                    ensure_ascii=False,
                ).encode()
                + b"\n"
            )
        else:
            raw = (
                "data: "
                + json.dumps(
                    {
                        "choices": [
                            {"delta": {"content": output}, "finish_reason": "stop"}
                        ]
                    },
                    ensure_ascii=False,
                )
                + "\n\ndata: [DONE]\n\n"
            ).encode()
        return httpx.Response(200, stream=ByteStream([raw]))

    mocked(monkeypatch, handler)


# 携带修订号、模型和独立请求标识提交指定的项目命令。
def run(client, project, model, command, **extra):
    body = {
        "expected_revision": project["revision"],
        "client_request_id": str(uuid4()),
        "model_config_id": model["id"],
        "command": command,
        **extra,
    }
    response = client.post(f"/api/v1/academic/projects/{project['id']}/runs", json=body)
    assert response.status_code == 201, response.text
    return response.json(), body


# 运行准备任务，取得生成的大纲并完成确认。
def prepare_and_confirm(client, project, model, dispatcher):
    run(client, project, model, "prepare")
    assert asyncio.run(process_one(dispatcher))
    project = detail(client, project)
    assert project["state"] == "awaiting_outline", project
    assert project["run"]["status"] == "completed" and not project["run"]["artifacts"]
    response = client.patch(
        f"/api/v1/academic/projects/{project['id']}/outline",
        json={
            "expected_revision": project["revision"],
            "outline": project["outline"],
            "confirmed": True,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


# 验证材料证据经大纲与章节写作后可按版本导出。
@pytest.mark.parametrize("protocol", ["ollama", "api"])
def test_academic_evidence_outline_sections_and_versioned_exports(
    environment, owner_engine, dispatcher, monkeypatch, protocol
):
    _, member, model, project, template = setup(environment, owner_engine, protocol)
    assert len(member.get("/api/v1/academic/templates").json()["items"]) == 8
    project = add_material(member, project, file=True)
    calls = []
    provider(monkeypatch, calls)
    project = prepare_and_confirm(member, project, model, dispatcher)
    evidence = member.get(f"/api/v1/academic/projects/{project['id']}/evidence").json()[
        "items"
    ]
    assert evidence and evidence[0]["quote_verified"] and evidence[0]["locator"]
    item, body = run(member, project, model, "compose")
    assert (
        member.post(
            f"/api/v1/academic/projects/{project['id']}/runs", json=body
        ).json()["run_id"]
        == item["run_id"]
    )
    assert asyncio.run(process_one(dispatcher))
    project = detail(member, project)
    assert project["state"] == "review_required", project
    assert len(project["document"]["sections"]) == len(template["sections"])
    assert project["document_revision"] > 1
    denied = member.post(
        f"/api/v1/academic/projects/{project['id']}/runs",
        json={
            **body,
            "client_request_id": str(uuid4()),
            "command": "export",
            "expected_revision": project["revision"],
        },
    )
    assert denied.status_code == 409
    accepted = member.post(
        f"/api/v1/academic/projects/{project['id']}/acceptance",
        json={
            "expected_revision": project["revision"],
            "document_revision": project["document_revision"],
        },
    )
    assert accepted.status_code == 200, accepted.text
    project = accepted.json()
    run(member, project, model, "export")
    assert asyncio.run(process_one(dispatcher))
    project = detail(member, project)
    assert project["state"] == "ready", project
    assert {item["format"] for item in project["exports"]} == {
        "docx",
        "pdf",
        "csv",
        "bib",
        "ris",
    }
    for item in project["exports"]:
        result = member.get("/api/v1/files/" + item["file_id"] + "/download")
        assert result.status_code == 200
        if item["format"] == "docx":
            doc = Document(io.BytesIO(result.content))
            text = "\n".join(p.text for p in doc.paragraphs)
            assert (
                "[1]" in text
                and "海洋结构疲劳试验研究" in text
                and "[[evidence:" not in text
            )
        if item["format"] == "csv":
            assert "原文" in result.content.decode("utf-8-sig")
    assert all("object" not in node for node in project["run"]["brief"])
    file_ids = {item["file_id"] for item in project["exports"]}
    run(member, project, model, "export")
    assert asyncio.run(process_one(dispatcher))
    assert {item["file_id"] for item in detail(member, project)["exports"]} == file_ids


# 验证学术引用有原文依据，且跨用户或组织的材料受访问范围约束。
def test_academic_quote_grounding_and_foreign_scope(
    environment, owner_engine, dispatcher, monkeypatch
):
    admin, member, model, project, _ = setup(environment, owner_engine)
    project = add_material(member, project)
    provider(monkeypatch, [], bad_quote=True)
    item, _ = run(member, project, model, "prepare")
    asyncio.run(process_one(dispatcher))
    failed = member.get("/api/v1/agents/runs/" + item["run_id"]).json()
    assert (
        failed["status"] == "failed"
        and failed["error_code"] == "ACADEMIC_EVIDENCE_INVALID"
    )
    with Session(owner_engine) as db:
        assert not list(
            db.scalars(
                select(WritingEvidence).where(
                    WritingEvidence.project_id == UUID(project["id"])
                )
            )
        )
    assert admin.get("/api/v1/academic/projects/" + project["id"]).status_code == 404
    assert (
        environment.client("two_admin")
        .get("/api/v1/academic/projects/" + project["id"])
        .status_code
        == 404
    )
    calls = []
    provider(monkeypatch, calls)
    assert (
        member.post("/api/v1/agents/runs/" + item["run_id"] + "/retry").status_code
        == 200
    )
    asyncio.run(process_one(dispatcher))
    assert detail(member, project)["state"] == "awaiting_outline"


# 验证章节检查点、锁定状态及修改后验收失效的规则。
def test_academic_section_checkpoint_lock_and_acceptance_invalidation(
    environment, owner_engine, dispatcher, monkeypatch
):
    _, member, model, project, _ = setup(
        environment, owner_engine, template="marine-report"
    )
    calls = []
    provider(monkeypatch, calls)
    project = prepare_and_confirm(member, project, model, dispatcher)
    provider(monkeypatch, calls, fail_section="methods")
    item, _ = run(member, project, model, "compose")
    asyncio.run(process_one(dispatcher))
    failed = detail(member, project)
    assert (
        failed["run"]["status"] == "failed" and len(failed["document"]["sections"]) == 2
    )
    calls.clear()
    provider(monkeypatch, calls)
    assert (
        member.post("/api/v1/agents/runs/" + item["run_id"] + "/retry").status_code
        == 200
    )
    asyncio.run(process_one(dispatcher))
    project = detail(member, project)
    assert project["state"] == "review_required"
    assert not any(
        payload.get("section", {}).get("id") in ("scope", "conditions")
        for payload in calls
        if "target_characters" in payload
    )
    response = member.post(
        f"/api/v1/academic/projects/{project['id']}/acceptance",
        json={
            "expected_revision": project["revision"],
            "document_revision": project["document_revision"],
        },
    )
    project = response.json()
    section = {**project["document"]["sections"][0], "locked": True}
    response = member.patch(
        f"/api/v1/academic/projects/{project['id']}/sections/{section['id']}",
        json={
            "expected_revision": project["revision"],
            "document_revision": project["document_revision"],
            "section": section,
        },
    )
    assert response.status_code == 200, response.text
    project = response.json()
    assert project["accepted_revision"] is None
    response = member.post(
        f"/api/v1/academic/projects/{project['id']}/runs",
        json={
            "expected_revision": project["revision"],
            "client_request_id": str(uuid4()),
            "model_config_id": model["id"],
            "command": "rewrite",
            "section_id": section["id"],
        },
    )
    assert response.status_code == 409


# 验证模板内容在执行时冻结，过期输入修订会被拒绝。
def test_academic_template_freeze_and_input_revision_conflicts(
    environment, owner_engine
):
    _, member, _, project, chosen = setup(
        environment, owner_engine, template="proposal-master"
    )
    with Session(owner_engine) as db:
        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE academic_template_versions SET sha256=:hash WHERE id=:id"),
                {"hash": "changed", "id": chosen["version_id"]},
            )
            db.commit()
    response = member.patch(
        "/api/v1/academic/projects/" + project["id"],
        json={"expected_revision": project["revision"], "title": "新题目"},
    )
    assert response.status_code == 200, response.text
    assert (
        member.patch(
            "/api/v1/academic/projects/" + project["id"],
            json={"expected_revision": project["revision"], "title": "旧版本覆盖"},
        ).status_code
        == 409
    )
    assert (
        member.post(
            "/api/v1/academic/projects",
            json={
                "template_version_id": chosen["version_id"],
                "title": "课题",
                "fields": {"undeclared": "字段"},
            },
        ).status_code
        == 422
    )


# 验证部分重写已有文稿时保留锁定章节。
def test_existing_document_partial_regeneration_and_locked_sections(
    environment, owner_engine, dispatcher, monkeypatch
):
    _, member, model, project, _ = setup(
        environment, owner_engine, template="marine-report"
    )
    calls = []
    provider(monkeypatch, calls)
    project = prepare_and_confirm(member, project, model, dispatcher)
    run(member, project, model, "compose")
    asyncio.run(process_one(dispatcher))
    project = detail(member, project)
    section = {
        **project["document"]["sections"][0],
        "locked": True,
        "blocks": [
            {"type": "paragraph", "text": "人工锁定的研究范围，后续生成必须保留。"}
        ],
    }
    response = member.patch(
        f"/api/v1/academic/projects/{project['id']}/sections/{section['id']}",
        json={
            "expected_revision": project["revision"],
            "document_revision": project["document_revision"],
            "section": section,
        },
    )
    assert response.status_code == 200, response.text
    project = response.json()
    provider(monkeypatch, calls, fail_section="methods")
    item, _ = run(member, project, model, "compose")
    asyncio.run(process_one(dispatcher))
    project = detail(member, project)
    assert (
        not project["document"]["complete"]
        and len(project["document"]["sections"]) == 6
    )
    assert project["document"]["sections"][0]["blocks"] == section["blocks"]
    assert (
        member.post(
            f"/api/v1/academic/projects/{project['id']}/acceptance",
            json={
                "expected_revision": project["revision"],
                "document_revision": project["document_revision"],
            },
        ).status_code
        == 409
    )
    provider(monkeypatch, calls)
    assert (
        member.post("/api/v1/agents/runs/" + item["run_id"] + "/retry").status_code
        == 200
    )
    asyncio.run(process_one(dispatcher))
    project = detail(member, project)
    assert (
        project["document"]["complete"]
        and project["document"]["sections"][0]["blocks"] == section["blocks"]
    )
    response = member.patch(
        "/api/v1/academic/projects/" + project["id"],
        json={
            "expected_revision": project["revision"],
            "fields": {**project["fields"], "research_question": "已经改变的研究问题"},
        },
    )
    assert response.status_code == 200, response.text
    project = prepare_and_confirm(member, response.json(), model, dispatcher)
    assert project["document_stale"]
    assert (
        member.post(
            f"/api/v1/academic/projects/{project['id']}/acceptance",
            json={
                "expected_revision": project["revision"],
                "document_revision": project["document_revision"],
            },
        ).status_code
        == 409
    )


# 验证共享知识撤权生效，并检查写作运行表的私有范围。
def test_academic_shared_knowledge_revocation_and_private_runtime_tables(
    environment, owner_engine, dispatcher, monkeypatch
):
    from app.models.knowledge import KnowledgeBase, KnowledgeDocument, KnowledgeChunk
    from app.models.access import KnowledgeGrant
    from app.core.config import get_settings
    from sqlalchemy import create_engine

    admin, member, model, project, _ = setup(environment, owner_engine)
    response = admin.post(
        "/api/v1/files",
        files={
            "file": (
                "shared.txt",
                "授权知识库的循环载荷试验资料，结果仅适用于指定海况。".encode(),
                "text/plain",
            )
        },
    )
    assert response.status_code == 201, response.text
    account = environment.accounts["one_admin"]
    with Session(owner_engine) as db, db.begin():
        kb = KnowledgeBase(
            org_id=account.org_id,
            owner_id=account.member_id,
            name="共享学术资料",
            visibility="organization",
        )
        db.add(kb)
        db.flush()
        kb_id = kb.id
        db.add(KnowledgeGrant(org_id=account.org_id, kb_id=kb.id, is_org=True, profile='reader_v1'))
        doc = KnowledgeDocument(
            org_id=account.org_id,
            owner_id=account.member_id,
            knowledge_base_id=kb.id,
            file_id=UUID(response.json()["id"]),
            status="ready",
            version=1,
            active_version=1,
        )
        db.add(doc)
        db.flush()
        doc_id = doc.id
        db.add(
            KnowledgeChunk(
                org_id=account.org_id,
                knowledge_base_id=kb.id,
                document_id=doc.id,
                document_version=1,
                position=0,
                content="授权知识库的循环载荷试验资料，结果仅适用于指定海况。",
                page=2,
                locator="第2页",
            )
        )
    response = member.post(
        f"/api/v1/academic/projects/{project['id']}/sources",
        json={
            "expected_revision": project["revision"],
            "title": "共享循环载荷研究",
            "knowledge_document_id": str(doc_id),
            "evidence_level": "fulltext",
        },
    )
    assert response.status_code == 201, response.text
    calls = []
    provider(monkeypatch, calls)
    project = prepare_and_confirm(member, response.json(), model, dispatcher)
    assert (
        member.get(f"/api/v1/academic/projects/{project['id']}/evidence").json()[
            "items"
        ][0]["page"]
        == 2
    )
    with Session(owner_engine) as db, db.begin():
        db.get(KnowledgeBase, kb_id).visibility = "private"
    assert (
        member.get(f"/api/v1/academic/projects/{project['id']}/evidence").status_code
        == 404
    )
    source_id = project["sources"][0]["id"]
    assert (
        member.get(
            f"/api/v1/academic/projects/{project['id']}/sources/{source_id}"
        ).status_code
        == 404
    )
    runtime = create_engine(get_settings().database_url, hide_parameters=True)
    try:
        with runtime.connect() as db:
            assert db.scalar(text("SELECT count(*) FROM writing_projects")) == 0
        with dispatcher.connect() as db:
            with pytest.raises(DBAPIError):
                db.execute(text("SELECT fields FROM writing_projects"))
    finally:
        runtime.dispose()


# 验证能取消正在等待模型的任务，输入变更后旧任务无法直接重试。
def test_academic_cancel_running_model_and_changed_input_blocks_old_retry(
    environment, owner_engine, dispatcher, monkeypatch
):
    _, member, model, project, _ = setup(
        environment, owner_engine, template="proposal-master"
    )
    connected = asyncio.Event()
    upstream = ByteStream([b"{}\n"], delay=20)

    # 标记模型流已建立并返回受控上游，供取消场景同步。
    def response(request):
        connected.set()
        return httpx.Response(200, stream=upstream)

    mocked(monkeypatch, response)
    item, _ = run(member, project, model, "prepare")

    # 等待工作进程真正连接模型后再取消任务，观察后续状态。
    async def cancel_started():
        task = asyncio.create_task(process_one(dispatcher))
        await asyncio.wait_for(connected.wait(), timeout=10)
        response = await asyncio.to_thread(
            member.post, "/api/v1/agents/runs/" + item["run_id"] + "/cancel"
        )
        assert response.status_code == 200
        await asyncio.wait_for(task, timeout=6)

    asyncio.run(cancel_started())
    project = detail(member, project)
    assert (
        project["run"]["status"] == "cancelled"
        and project["state"] == "cancelled"
        and upstream.closed
    )
    response = member.patch(
        "/api/v1/academic/projects/" + project["id"],
        json={"expected_revision": project["revision"], "target_length": 9000},
    )
    assert response.status_code == 200, response.text
    assert (
        member.post("/api/v1/agents/runs/" + item["run_id"] + "/retry").status_code
        == 409
    )


# 验证自定义学术专家绑定到对应写作项目。
def test_custom_academic_expert_is_bound_to_project(environment, owner_engine):
    admin, member, model, _, chosen = setup(
        environment, owner_engine, template="proposal-master"
    )
    skills = admin.get("/api/v1/admin/skills?page_size=100").json()["items"]
    response = admin.post(
        "/api/v1/admin/agents",
        json={
            "key": "custom-academic",
            "name": "专项开题专家",
            "executor_key": "academic_proposal",
            "is_enabled": True,
            "instructions": "专项事实边界写作指导",
            "skill_ids": [
                item["id"] for item in skills if item["key"].startswith("academic-")
            ],
        },
    )
    assert response.status_code == 201, response.text
    custom = response.json()
    response = member.post(
        "/api/v1/academic/projects",
        json={
            "template_version_id": chosen["version_id"],
            "agent_key": custom["key"],
            "title": "专项课题",
            "fields": {"research_question": "专项研究问题"},
        },
    )
    assert response.status_code == 201, response.text
    project = response.json()
    assert project["agent_id"] == custom["id"]
    item, _ = run(member, project, model, "prepare")
    from app.models.agents import AgentRun

    with Session(owner_engine) as db:
        saved = db.get(AgentRun, UUID(item["run_id"]))
        assert saved.definition_snapshot["instructions"] == "专项事实边界写作指导"
        assert len(saved.definition_snapshot["skill_packages"]) == 5
    assert (
        member.post("/api/v1/agents/runs/" + item["run_id"] + "/cancel").status_code
        == 200
    )


@pytest.fixture
def claimed_academic_job(environment, owner_engine):
    from app.models.agents import AgentJob

    _, member, model, project, _ = setup(environment, owner_engine)
    project = add_material(member, project)
    lease_token = uuid4()

    # 使真实 API 创建的任务从提交时就归本测试持有，避免与运行中的独立 Worker 抢任务。
    def claimed_job(mapper, connection, target):
        if target.org_id != environment.org_ids[0]:
            return
        target.status = 'running'
        target.lease_token = lease_token
        target.lease_until = connection.scalar(select(func.clock_timestamp())) + timedelta(seconds=20)

    event.listen(AgentJob, 'before_insert', claimed_job)
    try:
        item, _ = run(member, project, model, 'prepare')
    finally:
        event.remove(AgentJob, 'before_insert', claimed_job)
    account = environment.accounts['one_member']
    run_id = UUID(item['run_id'])
    with Session(owner_engine) as db:
        task = db.scalars(select(AgentJob).where(AgentJob.run_id == run_id)).one()
        job = dict(org_id=account.org_id, owner_id=account.member_id, run_id=run_id,
                   id=task.id, lease_token=lease_token)
        return job, member, project


def test_academic_heartbeat_during_checkpoint_and_reclaim(claimed_academic_job, owner_engine):
    """持有检查点行锁时跳过延期，后续仍检查租约所有权、取消和撤权。"""
    from app.integrations.models import ModelCallError
    from app.models.agents import AgentJob, AgentRun
    from app.models.entities import Membership
    from app.services import execution_access
    from app.workers import agent_worker

    job, _, _ = claimed_academic_job
    run_id = job['run_id']
    with Session(owner_engine) as db:
        original_deadline = db.get(AgentJob, job['id']).lease_until

    def heartbeat():
        asyncio.run(execution_access.bounded_renew(agent_worker.renew, job))

    with Session(owner_engine) as db, db.begin():
        db.scalar(select(AgentRun).where(AgentRun.id == run_id).with_for_update())
        db.scalar(select(AgentJob).where(AgentJob.id == job['id']).with_for_update())
        heartbeat()
        assert db.get(AgentJob, job['id']).lease_until == original_deadline
    heartbeat()
    with Session(owner_engine) as db, db.begin():
        task = db.get(AgentJob, job['id'])
        assert task.lease_until > original_deadline
        task.lease_until = db.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
    with pytest.raises(ModelCallError) as error:
        heartbeat()
    assert error.value.code == 'AGENT_LEASE_LOST'

    with Session(owner_engine) as db, db.begin():
        task = db.get(AgentJob, job['id'])
        task.lease_until = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=60)
        task.lease_token = uuid4()
    with pytest.raises(ModelCallError) as error:
        heartbeat()
    assert error.value.code == 'AGENT_LEASE_LOST'
    with Session(owner_engine) as db, db.begin():
        db.get(AgentJob, job['id']).lease_token = job['lease_token']
        db.get(AgentRun, run_id).cancel_requested = True
    with pytest.raises(ModelCallError) as error:
        heartbeat()
    assert error.value.code == 'AGENT_CANCELLED'
    with Session(owner_engine) as db, db.begin():
        db.get(AgentRun, run_id).cancel_requested = False
        db.get(Membership, job['owner_id']).execution_epoch += 1
    with pytest.raises(ModelCallError) as error:
        heartbeat()
    assert error.value.code == 'EXECUTION_REVOKED'

def set_near_lease(db, job):
    from app.models.agents import AgentJob

    deadline = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=2)
    db.get(AgentJob, job['id']).lease_until = deadline
    return deadline


def wait_for_expiration(db, deadline):
    # 使用数据库时间，在剩余期限之后才释放待测事务，避免主机时钟差和盲等。
    db.execute(text("select pg_sleep(greatest(0, extract(epoch from (:deadline - clock_timestamp()))) + .05)"),
               {'deadline': deadline})


def test_project_lock_wait_beyond_lease_cannot_create_checkpoint(claimed_academic_job, owner_engine, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.integrations.models import ModelCallError
    from app.models.academic import WritingProject
    from app.models.agents import AgentStep
    from app.modules.academic import workflow

    job, _, project = claimed_academic_job
    reached_project = Event()
    original = workflow.service.own

    def observed_project_read(db, ctx, project_id, **kwargs):
        reached_project.set()
        return original(db, ctx, project_id, **kwargs)

    monkeypatch.setattr(workflow.service, 'own', observed_project_read)
    key = 'expired-project-lock'
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(owner_engine) as blocker, blocker.begin():
            blocker.scalar(select(WritingProject).where(WritingProject.id == UUID(project['id'])).with_for_update())
            with Session(owner_engine) as setup_db, setup_db.begin():
                deadline = set_near_lease(setup_db, job)
            result = pool.submit(workflow.load_node, job, key, 'sample')
            assert reached_project.wait(5)
            wait_for_expiration(blocker, deadline)
        with pytest.raises(ModelCallError) as error:
            result.result(timeout=10)
    assert error.value.code == 'AGENT_LEASE_LOST'
    with Session(owner_engine) as db:
        assert db.scalar(select(AgentStep.id).where(AgentStep.run_id == job['run_id'], AgentStep.name == key)) is None


def test_late_completion_and_expired_owner_cannot_finalize(claimed_academic_job, owner_engine, dispatcher, monkeypatch):
    from app.integrations.models import ModelCallError
    from app.models.agents import AgentJob, AgentRun, AgentStep
    from app.modules.academic import workflow
    from app.services import agent_runs
    from app.workers import agent_worker

    job, member, _ = claimed_academic_job
    key = 'exporting'
    workflow.load_node(job, key, 'sample')
    agent_runs.start_step(job, key)
    with Session(owner_engine) as db, db.begin():
        deadline = set_near_lease(db, job)
    # 真实完成函数会清空 lease_until 并更新项目、任务、会话与事件。
    # 在 flush 后跨过原租约；这些更新必须一起回滚。
    with pytest.raises(ModelCallError) as error:
        with workflow.checked(job) as (db, item, task, project):
            workflow.complete(db, item, task, project, 'ready', 'deadline check')
            db.flush()
            wait_for_expiration(db, deadline)
    assert error.value.code == 'AGENT_LEASE_LOST'
    agent_runs.finish_error(job, error.value.code)
    with Session(owner_engine) as db:
        item, task = db.get(AgentRun, job['run_id']), db.get(AgentJob, job['id'])
        assert item.status == 'running' and item.last_error_code is None
        assert task.status == 'running' and task.lease_token == job['lease_token']
        assert task.lease_until == deadline
        step = db.scalar(select(AgentStep).where(AgentStep.run_id == item.id, AgentStep.name == key))
        assert step.status == 'running' and 'external_outcome' not in step.details

    async def forbidden_replay(job):
        pytest.fail('接管过期运行只允许收尾，不能重放业务步骤')

    monkeypatch.setattr(agent_worker, 'execute', forbidden_replay)
    assert asyncio.run(agent_worker.process_one(dispatcher))
    response = member.get('/api/v1/agents/runs/' + str(job['run_id']))
    assert response.status_code == 200
    report = response.json()
    assert report['error_code'] == 'EXECUTION_RECOVERY_REQUIRED'
    assert not report['can_retry'] and report['retry_blocked_code'] == 'EXTERNAL_OUTCOME_UNKNOWN'
