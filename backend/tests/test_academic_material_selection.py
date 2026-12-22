"""用合成长文检查材料选择器能保留相关尾段，并验证旧快照仍沿用原来的选段。

用合成段落构造材料选择场景，无需数据库或模型请求。
"""
import asyncio
import copy
from types import SimpleNamespace
from uuid import UUID

import pytest
from starlette.exceptions import HTTPException

from app.integrations.models import ModelCallError, ModelConnection
from app.modules.academic import materials, service, workflow
from app.modules.academic.contracts import EvidenceResult


# 构造带标识、页码及定位描述的材料段落。
def passage(ident, text, page=1):
    return {"id": ident, "text": text, "page": page, "locator": f"page {page}"}


# 构造带版本及来源元数据的可用知识材料。
def knowledge_source():
    return SimpleNamespace(id=UUID(int=1000), title="Document", authors="", year="", doi="",
        evidence_level="full_text", metadata_status="unverified", file_sha256="digest",
        document_version=1, passages=[], knowledge_document_id=UUID(int=1001), file_id=UUID(int=1002))


# 用指定文本构造带稳定顺序的分块，隔离外部依赖以测试快照选择。
def fake_snapshot(monkeypatch, rows, *, version=2, query="hydrodynamic fatigue"):
    monkeypatch.setattr(materials, "validate_access", lambda *args: None)
    chunks = [SimpleNamespace(id=UUID(int=i + 1), content=text, page=i + 1,
        locator=f"page {i + 1}", chapter_path="") for i, text in enumerate(rows)]
    db = SimpleNamespace(scalars=lambda query: iter(chunks))
    return materials.snapshot(db, SimpleNamespace(org_id=UUID(int=2000)), knowledge_source(),
        query=query, selection_version=version)


# 验证超过十万字符的文档仍能保留靠近末尾的相关段落。
def test_knowledge_snapshot_can_retain_relevant_tail_beyond_100k(monkeypatch):
    rows = ["unrelated background " * 45] * 200
    rows[-1] = "hydrodynamic fatigue conclusion: measured fatigue decreased."
    value = fake_snapshot(monkeypatch, rows)
    assert value["original_characters"] == sum(map(len, rows))
    assert value["selected_characters"] <= 100000
    assert value["selected_characters"] == sum(len(item["text"]) for item in value["passages"])
    assert value["truncated"] is True
    tail = next(item for item in value["passages"] if item["page"] == 200)
    assert tail["source_passage_id"] == str(UUID(int=200))
    assert tail["offset"] == 0 and tail["locator"] == "page 200"
    selected = materials.selected_passages(value, "hydrodynamic fatigue", selection_version=2)
    assert selected[0]["page"] == 200
    assert selected[0]["id"] == tail["id"], "already-windowed snapshots must keep stable IDs"
    assert sum(len(item["text"]) for item in selected) <= 12000


# 验证旧版快照和选择器沿用已保存的开头段落。
def test_legacy_snapshot_and_selector_keep_the_saved_head_selection(monkeypatch):
    rows = ["background " * 90] * 200
    rows[-1] = "hydrodynamic fatigue conclusion"
    old = fake_snapshot(monkeypatch, rows, version=1)
    assert "selection_version" not in old and "truncated" not in old
    assert all(item["page"] < 200 for item in old["passages"])
    assert all("source_passage_id" not in item for item in old["passages"])
    text = "x" * 4500 + " hydrodynamic fatigue conclusion"
    selected = materials.selected_passages({"passages": [passage("p0", text)]}, "hydrodynamic", limit=1000)
    assert selected == [passage("p0", text[:1000])]


# 验证先按相关性排序再截断窗口，且引文偏移仍对应原文。
def test_window_ranking_precedes_truncation_and_preserves_exact_quote_offsets():
    text = "x" * 4500 + " hydrodynamic fatigue conclusion"
    source = {"passages": [passage("p0", text, 12)], "evidence_level": "full_text"}
    before = copy.deepcopy(source)
    selected = materials.selected_passages(source, "hydrodynamic fatigue", limit=1000, selection_version=2)
    assert "hydrodynamic" in selected[0]["text"]
    for item in selected:
        assert text[item["offset"]:item["offset"] + len(item["text"])] == item["text"]
        assert item["page"] == 12 and item["locator"] == "page 12"
    evidence = workflow.valid_evidence({"items": [{"passage_id": selected[0]["id"],
        "quote": "hydrodynamic fatigue conclusion", "finding": "A reported conclusion"}], "gaps": []}, selected, source)
    assert evidence["items"][0]["quote_verified"] is True
    assert evidence["items"][0]["source_passage_id"] == "p0"
    assert evidence["items"][0]["offset"] == selected[0]["offset"]
    assert source == before
    with pytest.raises(ModelCallError, match="原文"):
        workflow.valid_evidence({"items": [{"passage_id": selected[0]["id"], "quote": "fabricated quotation"}]}, selected, source)


# 验证无命中时的选段顺序可复现，并覆盖文档首尾。
def test_no_match_selection_is_deterministic_and_covers_document_ends():
    source = {"passages": [passage(f"p{i}", str(i) * 1500, i + 1) for i in range(40)]}
    before = copy.deepcopy(source)
    first = materials.selected_passages(source, "unknown scientific question", selection_version=2)
    assert first == materials.selected_passages(source, "unknown scientific question", selection_version=2)
    assert {1, 40}.issubset({row["page"] for row in first})
    assert sum(len(item["text"]) for item in first) <= 12000
    assert source == before
    assert materials.selected_passages(source, "", limit=49, selection_version=2) == []
    assert materials.selected_passages({"passages": []}, "", selection_version=2) == []


# 验证文档超过扫描上限时明确拒绝生成快照。
def test_snapshot_rejects_abnormal_documents_above_bounded_scan(monkeypatch):
    monkeypatch.setattr(materials, "get_settings", lambda: SimpleNamespace(rag_max_chunks=10))
    with pytest.raises(ModelCallError) as error:
        fake_snapshot(monkeypatch, ["x" * 30001])
    assert error.value.code == "ACADEMIC_SOURCE_TOO_LARGE"


# 验证正常分块重叠与标题前缀不会误触扫描上限。
def test_legitimate_chunk_overlap_and_heading_prefixes_do_not_exceed_the_scan_bound(monkeypatch):
    from app.modules.rag.parsing import Block
    from app.modules.rag.splitting import split_blocks
    text = "第一章" + ("标题" * 60) + "\n" + ("a" * 899 + ".") * 200
    chunks = split_blocks([Block(text, 1, "p1")], 256, 127)
    rows = [item["content"] for item in chunks]
    assert sum(map(len, rows)) > 2 * len(text)
    assert len(chunks) <= 5000 and max(map(len, rows)) <= 3000
    monkeypatch.setattr(materials, "get_settings", lambda: SimpleNamespace(rag_max_characters=len(text), rag_max_chunks=5000))
    value = fake_snapshot(monkeypatch, rows)
    assert value["original_characters"] == sum(map(len, rows)), "coverage counts chunk characters, including overlap"
    assert value["selected_characters"] <= 100000 and value["truncated"] is True


# 验证空分块同样计入扫描行数。
def test_empty_chunks_cannot_bypass_the_row_scan_limit(monkeypatch):
    monkeypatch.setattr(materials, "get_settings", lambda: SimpleNamespace(rag_max_characters=2000000, rag_max_chunks=10))
    with pytest.raises(ModelCallError) as error:
        fake_snapshot(monkeypatch, [""] * 11)
    assert error.value.code == "ACADEMIC_SOURCE_TOO_LARGE"
    legacy = fake_snapshot(monkeypatch, ["short text"] * 11, version=1)
    assert len(legacy["passages"]) == 11, "old snapshots must retain their prior limit semantics"


# 验证选择快照段落前已经复核来源权限与版本。
def test_access_and_version_checks_still_run_before_snapshot_selection(monkeypatch):
    source = knowledge_source()
    ctx = SimpleNamespace(org_id=UUID(int=1), member=SimpleNamespace(id=UUID(int=2)),
        user=SimpleNamespace(id=UUID(int=3)), permissions={"files:read"})
    reads = []
    db = SimpleNamespace(scalars=lambda query: reads.append(query), get=lambda *args: None)
    monkeypatch.setattr(materials.catalog, "document", lambda *args, **kwargs:
        SimpleNamespace(active_version=2, file_id=source.file_id))
    with pytest.raises(HTTPException) as error:
        materials.snapshot(db, ctx, source, selection_version=2, query="fatigue")
    assert error.value.status_code == 409
    assert reads == []
    # 模拟来源访问被拒绝，检查选段是否会提前停止。
    def denied(*args, **kwargs):
        raise HTTPException(403, "denied")
    monkeypatch.setattr(materials.catalog, "document", denied)
    with pytest.raises(HTTPException) as error:
        materials.snapshot(db, ctx, source, selection_version=2)
    assert error.value.status_code == 403 and reads == []


# 验证上传文件在生成快照前仍受大小及哈希校验约束。
def test_uploaded_file_limit_and_hash_validation_remain_unchanged(monkeypatch):
    import hashlib
    import io
    class Handle(io.BytesIO):
        # 提供模拟存储响应的连接释放接口。
        def release_conn(self):
            pass
    raw = b"synthetic"
    monkeypatch.setattr(materials, "object_storage", lambda: SimpleNamespace(get_object=lambda *args: Handle(raw)))
    monkeypatch.setattr(materials, "get_settings", lambda: SimpleNamespace(max_upload_bytes=1000))
    monkeypatch.setattr(materials, "parse_document", lambda *args: [SimpleNamespace(text="x" * 100001, page=1, locator="p1")])
    value = {"bucket": "test", "key": "test", "name": "test.txt", "sha256": hashlib.sha256(raw).hexdigest()}
    with pytest.raises(ModelCallError) as error:
        materials.parse_file(value)
    assert error.value.code == "ACADEMIC_SOURCE_TOO_LARGE"
    with pytest.raises(ModelCallError) as error:
        materials.parse_file({**value, "sha256": "incorrect"})
    assert error.value.code == "ACADEMIC_SOURCE_CHANGED"


# 截取准备阶段发送的证据载荷，便于直接核对各来源入选的材料。
def capture_prepare(monkeypatch, brief):
    payloads = {}
    # 运行材料计算节点并保存证据节点的输入，按实际节点使用验证回调。
    async def fake_node(job, frozen, key, payload, **kwargs):
        if key == "materials":
            return kwargs["compute"]()
        if key.startswith("evidence:"):
            payloads[key] = payload
            return kwargs["validate"]({"items": [], "gaps": ["Synthetic run"]})
        return {"sections": []}
    monkeypatch.setattr(workflow, "node", fake_node)
    monkeypatch.setattr(workflow, "fit_items", lambda frozen, role, schema, payload, key, items: {**payload, key: items})
    monkeypatch.setattr(workflow, "finish_prepare", lambda *args: None)
    asyncio.run(workflow.prepare({"run_id": UUID(int=9)}, {"brief": brief}))
    return payloads


# 验证仅新版运行启用新选择策略，且每个来源都能保留证据。
@pytest.mark.parametrize("version", [1, 2])
def test_prepare_uses_new_selection_only_for_versioned_runs_and_keeps_each_source(monkeypatch, version):
    sources = [{"id": str(UUID(int=i + 10)), "evidence_level": "full_text",
        "passages": [passage("p0", "x" * 4500 + " hydrodynamic fatigue conclusion", i + 1)]} for i in range(3)]
    brief = {"sources": sources, "title": "hydrodynamic", "fields": {"research_goal": "fatigue"},
        "instructions": "conclusion", "template": {"requires_sources": False, "sections": []}}
    if version == 2:
        brief["_material_selection_version"] = 2
    captured = capture_prepare(monkeypatch, brief)
    assert len(captured) == 3
    for source in sources:
        spans = captured["evidence:" + source["id"]]["passages"]
        if version == 2:
            assert "hydrodynamic" in spans[0]["text"]
            assert spans[0]["offset"] == 4500
        else:
            ranked = materials.selected_passages(source, service.json_text(brief["fields"]))
            legacy = [{**item, "id": item["id"] + ":" + str(offset), "text": item["text"][offset:offset + 1500]}
                for item in ranked for offset in range(0, len(item["text"]), 1500)]
            assert spans == legacy, "legacy resumed node payloads must retain their original digest"


# 验证压缩模型输入以适应预算时优先保留已选的尾部证据。
def test_model_budget_fitting_keeps_tail_evidence_first(monkeypatch):
    source = {"passages": [passage("p0", "x" * 4500 + " hydrodynamic fatigue conclusion")]}
    selected = materials.selected_passages(source, "hydrodynamic fatigue", selection_version=2)
    monkeypatch.setattr(workflow, "activate", lambda *args: {"display_name": "Evidence", "instructions": "", "guidance": ""})
    frozen = {"definition": {"instructions": ""}, "window": 4096,
        "connection": ModelConnection("api", "chat", "http://unused.invalid", "model", .2, 512, "")}
    fitted = workflow.fit_items(frozen, "academic-evidence", EvidenceResult, {"question": "hydrodynamic fatigue"}, "passages", selected)
    assert "hydrodynamic" in fitted["passages"][0]["text"]
    assert len(fitted["passages"]) <= len(selected)


# 验证选段查询采用冻结的字段值，避免字段名干扰相关性。
def test_selection_query_uses_frozen_values_without_field_key_noise():
    query = materials.selection_query("hydrodynamic", {"irrelevant_schema_key": "fatigue"}, "conclusion")
    assert all(term in query for term in ("hydrodynamic", "fatigue", "conclusion"))
    assert "irrelevant_schema_key" not in query
