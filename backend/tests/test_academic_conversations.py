"""验证学术项目与会话的绑定、写作轮次的持久化，以及跨所有者或错误专家绑定被拒绝。"""

import asyncio
from uuid import uuid4

import pytest

from tests.test_academic_writing import (
    academic_dispatcher,
    add_material,
    detail,
    provider,
    run,
    setup,
)
from app.workers.agent_worker import process_one


# 复用学术任务调度夹具，为会话测试提供相同的执行环境。
@pytest.fixture(name="dispatcher")
def academic_chat_dispatcher():
    yield from academic_dispatcher.__wrapped__()


# 验证学术会话绑定模板，并持久化真实问答轮次。
def test_academic_conversation_binds_template_and_persists_real_turns(
    environment, owner_engine, dispatcher, monkeypatch
):
    _, member, model, _, chosen = setup(
        environment, owner_engine, template="proposal-master"
    )
    response = member.post(
        "/api/v1/conversations",
        json={
            "title": "新会话",
            "agent_key": "academic-proposal",
            "model_config_id": model["id"],
        },
    )
    assert response.status_code == 201, response.text
    conversation = response.json()
    path = "/api/v1/academic/conversations/" + conversation["id"]
    assert member.get(path).json() == {"project": None}
    body = {
        "conversation_id": conversation["id"],
        "template_version_id": chosen["version_id"],
        "title": "会话中的海洋结构研究",
        "fields": {"research_question": "循环载荷疲劳的试验边界是什么？"},
    }
    response = member.post("/api/v1/academic/projects", json=body)
    assert response.status_code == 201, response.text
    project = response.json()
    assert project["conversation_id"] == conversation["id"]
    assert member.post("/api/v1/academic/projects", json=body).status_code == 409
    assert not member.get("/api/v1/conversations").json()["items"]
    project = add_material(member, project, file=True)
    calls = []
    provider(monkeypatch, calls)
    text = "请基于上传的真实材料，规划硕士开题报告，区分已有结论与拟开展工作。"
    item, request = run(member, project, model, "prepare", message=text)
    assert (
        member.post(
            f"/api/v1/academic/projects/{project['id']}/runs", json=request
        ).json()["run_id"]
        == item["run_id"]
    )
    history = member.get(f"/api/v1/conversations/{conversation['id']}/messages").json()
    assert history["total"] == 2
    assert history["items"][0]["content"] == text and history["items"][0]["attachments"]
    assert history["items"][1]["status"] == "streaming"
    assert (
        member.get("/api/v1/conversations").json()["items"][0]["id"]
        == conversation["id"]
    )
    assert asyncio.run(process_one(dispatcher))
    project = detail(member, project)
    assert project["state"] == "awaiting_outline"
    assistant = member.get(
        f"/api/v1/conversations/{conversation['id']}/messages"
    ).json()["items"][1]
    assert assistant["status"] == "complete" and "提纲" in assistant["content"]
    assert assistant["run"]["academic_project_id"] == project["id"]
    assert (
        next(call for call in calls if "required_sections" in call)["user_instructions"]
        == text
    )
    project = member.patch(
        f"/api/v1/academic/projects/{project['id']}/outline",
        json={
            "expected_revision": project["revision"],
            "outline": project["outline"],
            "confirmed": True,
        },
    ).json()
    run(member, project, model, "compose", message="确认提纲，开始撰写。")
    assert asyncio.run(process_one(dispatcher))
    history = member.get(f"/api/v1/conversations/{conversation['id']}/messages").json()
    assert history["total"] == 4 and history["items"][-1]["status"] == "complete"
    assert "依据指定材料" in history["items"][-1]["content"]
    restored = member.get(path).json()["project"]
    assert restored["document"]["complete"] and restored["state"] == "review_required"
    assert (
        member.get(f"/api/v1/academic/projects/{project['id']}/conversation").json()[
            "conversation_id"
        ]
        == conversation["id"]
    )


# 验证会话拒绝绑定其他成员的项目或不匹配的专家。
def test_academic_conversation_rejects_foreign_or_wrong_expert_binding(
    environment, owner_engine
):
    _, member, _, _, template = setup(
        environment, owner_engine, template="proposal-master"
    )
    other = environment.client("two_member")
    foreign = other.post("/api/v1/conversations", json={"title": "私有会话"}).json()
    body = {
        "template_version_id": template["version_id"],
        "title": "测试绑定",
        "fields": {},
        "conversation_id": foreign["id"],
    }
    assert member.post("/api/v1/academic/projects", json=body).status_code == 404
    assert (
        member.get("/api/v1/academic/conversations/" + foreign["id"]).status_code == 404
    )
    wrong = member.post("/api/v1/conversations", json={"title": "普通会话"}).json()
    body["conversation_id"] = wrong["id"]
    assert member.post("/api/v1/academic/projects", json=body).status_code == 409
    assert (
        member.get("/api/v1/academic/conversations/" + str(uuid4())).status_code == 404
    )


# 验证归档学术会话会阻止旧工作进程继续和新执行重新进入。
def test_archived_academic_conversation_stops_old_worker_and_blocks_reentry(
    environment, owner_engine, dispatcher
):
    _, member, model, project, _ = setup(
        environment, owner_engine, template="proposal-master"
    )
    item, _ = run(member, project, model, "prepare", message="规划开题报告。")
    assert (
        member.delete("/api/v1/conversations/" + project["conversation_id"]).status_code
        == 200
    )
    assert asyncio.run(process_one(dispatcher))
    assert (
        member.get("/api/v1/agents/runs/" + item["run_id"]).json()["status"] == "failed"
    )
    assert (
        member.get(
            "/api/v1/academic/conversations/" + project["conversation_id"]
        ).status_code
        == 404
    )
    assert member.get("/api/v1/academic/projects/" + project["id"]).status_code == 404
