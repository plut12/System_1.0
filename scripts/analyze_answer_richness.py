"""只读统计已有回答的篇幅与结构，输出汇总指标供回答丰富度分析和对照实验使用。

运行 backend/.venv/Scripts/python.exe scripts/analyze_answer_richness.py。计数反映结构与词汇特征，不能衡量事实准确性或语义质量。
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from statistics import mean, median
import sys

ROOT = Path(__file__).resolve().parents[1]
DIMENSIONS = {
    "definition_goal": r"定义|指的是|目标|旨在|核心问题|是一种|是什么|目的",
    "mechanism_steps": r"机制|流程|步骤|阶段|模块|通过|首先|然后|算法",
    "evidence_results": r"实验|结果|数据|评估|指标|证据|\[\d+\]|来源",
    "application_example": r"应用|场景|例如|比如|举例|示例|实践|部署|落地",
    "comparison_tradeoff": r"相比|对比|比较|区别|差异|优点|优势|代价|权衡|成本",
    "limitations_conditions": r"局限|限制|不足|风险|缺点|条件|不确定|无法|不能|缺乏|待核实",
}


def metrics(content: str) -> dict:
    """返回可重复计算的计数，不保留输入或命中的短语。"""
    nonspace = re.sub(r"\s", "", content)
    prose = re.sub(r"```[\s\S]*?```", "", content)
    sentences = [re.sub(r"\s+", "", item).strip("#*_- ")
                 for item in re.split(r"[。！？!?；;]+|(?<=[.!?])\s+|\n+", prose)]
    sentences = [item for item in sentences if len(item) >= 6]
    citations = re.findall(r"(?<!!)\[(\d{1,3})\](?!\()", content)
    dimensions = {key: bool(re.search(pattern, content, re.I)) for key, pattern in DIMENSIONS.items()}
    return {
        "characters": len(content), "nonspace_characters": len(nonspace),
        "paragraphs": len([p for p in re.split(r"\n\s*\n", content.strip()) if p.strip()]),
        "headings": len(re.findall(r"^\s{0,3}#{1,6}\s+\S", content, re.M)),
        "list_items": len(re.findall(r"^\s*(?:[-*+]\s+|\d+[.)、]\s*|[一二三四五六七八九十]+[、．.]\s*)\S", content, re.M)),
        "table_rows": len(re.findall(r"^\s*\|.*\|\s*$", content, re.M)),
        "citation_mentions": len(citations), "unique_citation_numbers": len(set(citations)),
        "sentence_units": len(sentences),
        "unique_sentence_ratio": round(len(set(sentences)) / len(sentences), 4) if sentences else None,
        "sentence_units_per_1000_chars": round(1000 * len(sentences) / len(nonspace), 2) if nonspace else 0,
        "citations_per_1000_chars": round(1000 * len(citations) / len(nonspace), 2) if nonspace else 0,
        "dimension_keyword_hits": dimensions, "dimension_keyword_count": sum(dimensions.values()),
    }


# 汇总样本的篇幅、结构等指标和分布，空样本集合单独处理。
def summarize(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0}
    measured = [r["metrics"] for r in rows]
    lengths = sorted(m["characters"] for m in measured)
    summary = {"n": len(rows), "characters_mean": round(mean(lengths), 2),
               "characters_median": median(lengths), "characters_min": lengths[0],
               "characters_max": lengths[-1],
               "under_500_count": sum(n < 500 for n in lengths),
               "under_1000_count": sum(n < 1000 for n in lengths)}
    for key in ("paragraphs", "headings", "list_items", "table_rows", "citation_mentions",
                "unique_citation_numbers", "sentence_units_per_1000_chars", "dimension_keyword_count"):
        summary[key + "_mean"] = round(mean(m[key] for m in measured), 2)
    for key in ("headings", "list_items", "table_rows", "citation_mentions"):
        summary[key + "_present_count"] = sum(m[key] > 0 for m in measured)
    summary["dimension_keyword_presence_count"] = {
        key: sum(m["dimension_keyword_hits"][key] for m in measured) for key in DIMENSIONS
    }
    summary["finish_reasons"] = dict(Counter(r["finish_reason"] or "unrecorded" for r in rows))
    summary["history_truncated_count"] = sum(r["history_truncated"] is True for r in rows)
    summary["history_truncation_unknown_count"] = sum(r["history_truncated"] is None for r in rows)
    return summary


# 只查询分析所需的回答与运行字段，提取指标后供分组汇总使用。
def load_database(org_slug: str) -> tuple[list[dict], list[dict], dict]:
    sys.path.insert(0, str(ROOT / "backend"))
    from sqlalchemy import create_engine, text
    from app.core.config import get_settings

    settings = get_settings()
    engine = create_engine(settings.migration_database_url or settings.database_url,
                           hide_parameters=True, connect_args={"connect_timeout": 5})
    # 显式列出需要查询的 SQL 字段，避免意外导出凭据或完整提示词。
    query = text("""
        SELECT m.id, m.created_at, m.status, m.content, m.run_details,
               c.chat_mode, c.agent_key, c.skill_id, u.content AS question,
               o.slug AS org_slug
        FROM messages m JOIN conversations c ON c.id=m.conversation_id
        JOIN organizations o ON o.id=m.org_id
        LEFT JOIN messages u ON u.id=m.reply_to_id AND u.org_id=m.org_id
        WHERE m.role='assistant' AND o.slug=:org_slug ORDER BY m.created_at, m.id
    """)
    with engine.connect() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        rows = list(db.execute(query, {"org_slug": org_slug}).mappings())
        models = [dict(row) for row in db.execute(text("""
            SELECT m.model_name, m.provider, m.temperature, m.max_tokens,
                   m.context_window_tokens, m.is_default
            FROM model_configs m JOIN organizations o ON o.id=m.org_id
            WHERE m.model_type='chat' AND m.is_enabled AND o.slug=:org_slug
            ORDER BY m.is_default DESC, m.model_name
        """), {"org_slug": org_slug}).mappings()]
        inventory = dict(db.execute(text("""
            SELECT count(*) AS all_messages, count(*) FILTER (WHERE role='user') AS user_messages
            FROM messages m JOIN organizations o ON o.id=m.org_id WHERE o.slug=:org_slug
        """), {"org_slug": org_slug}).mappings().one())
    engine.dispose()
    records = []
    for row in rows:
        run = row["run_details"] or {}
        rag = run.get("rag") or {}
        question = row["question"] or ""
        mode_value = run.get("mode")
        mode = mode_value.get("key") if isinstance(mode_value, dict) else mode_value
        mode = mode or row["chat_mode"]
        # 以已保存的运行元数据为准，优先于事后可能变更的会话绑定。
        kind = ("agent" if run.get("agent_key") or run.get("agent_run_id") else
                "task_or_plan" if run.get("task_run_id") or mode == "plan" else
                "rag" if rag else "ordinary_qa")
        is_greeting = bool(re.fullmatch(r"[\s，。？！!?]*(?:你好|您好|hi|hello|你是谁[啊呀]?|你是什么模型)[\s，。？！!?]*", question, re.I))
        explicit_brief = bool(re.search(r"简答|简要|简洁|一句话|简短|不超过\s*\d+\s*字|\d+\s*字以内", question))
        test_labeled = bool(re.match(r"test[-_]", row["org_slug"], re.I) or re.search(
            r"隔离测试|烟雾测试|冒烟测试|浏览器测试|测试消息|\bsmoke\b|\bprobe\b", question, re.I))
        candidates = rag.get("candidates") or []
        diagnostics = run.get("diagnostics") or {}
        stream = diagnostics.get("stream") or {}
        memory = run.get("memory") or {}
        records.append({
            "message_id": str(row["id"]), "created_at": row["created_at"].isoformat(),
            "status": row["status"], "kind": kind, "question_sha256": hashlib.sha256(question.encode()).hexdigest(),
            "greeting": is_greeting, "explicit_brief_request": explicit_brief,
            "test_labeled_heuristic": test_labeled, "metrics": metrics(row["content"]),
            "finish_reason": run.get("finish_reason"), "model_name": run.get("model_name"),
            "history_truncated": memory.get("history_truncated"),
            "historical_input_budget": memory.get("input_budget"), "historical_input_estimate": memory.get("input_estimate"),
            "historical_output_tokens": diagnostics.get("output_tokens"),
            "historical_max_output_tokens": stream.get("max_output_tokens"),
            "retrieval": None if not rag else {
                "evidence_count": rag.get("evidence_count"), "valid_citations": len(rag.get("citations") or []),
                "candidate_characters": sum(len(item.get("text") or "") for item in candidates),
                "max_candidate_characters": max((len(item.get("text") or "") for item in candidates), default=0),
                "distinct_documents": len({item.get("document_id") for item in candidates}),
                "strategy": rag.get("strategy"), "rerank": rag.get("rerank"),
                "degraded": rag.get("degraded"), "query_context_added": rag.get("query_context_added"),
            },
        })
    return records, models, inventory


# 解析输入与输出选项，执行只读审计并生成回答结构的汇总报告。
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org-slug", default="haigong")
    parser.add_argument("--output", type=Path, default=ROOT / "docs/answer-richness-2026-11-16/baseline.json")
    args = parser.parse_args()
    records, models, inventory = load_database(args.org_slug)
    complete = [r for r in records if r["status"] == "complete"]
    substantive = [r for r in complete if r["kind"] in ("ordinary_qa", "rag")
                   and not (r["greeting"] or r["explicit_brief_request"] or r["test_labeled_heuristic"])]
    groups = {"all_complete_mixed": summarize(complete), "substantive_qa": summarize(substantive)}
    for kind in ("ordinary_qa", "rag", "task_or_plan", "agent"):
        groups[kind + "_complete"] = summarize([r for r in complete if r["kind"] == kind])
    groups["ordinary_substantive_qa"] = summarize([r for r in substantive if r["kind"] == "ordinary_qa"])
    result = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(), "organization": args.org_slug,
        "source": "read-only repeatable-read database snapshot; all assistant messages in selected organization",
        "inventory": {**inventory, "assistant_messages": len(records),
                      "status_counts": dict(Counter(r["status"] for r in records)),
                      "complete_greetings": sum(r["greeting"] for r in complete),
                      "complete_explicit_brief": sum(r["explicit_brief_request"] for r in complete),
                      "test_labeled_count": sum(r["test_labeled_heuristic"] for r in records)},
        "metric_limitations": [
            "Characters include Markdown and whitespace; nonspace_characters is separate; neither equals tokens.",
            "Paragraphs are blank-line-delimited blocks, table_rows includes header/separator rows.",
            "Sentence units split on sentence punctuation/newlines; exact duplication only, not paraphrase detection.",
            "Six keyword dimensions and citation density are proxies, not semantic coverage, factuality or grounding scores.",
            "Historical messages span models/versions; current model settings do not prove historical configuration.",
            "Test and brief-request detection are lexical heuristics; absence does not establish production provenance.",
            "Small convenience sample cannot establish a population-level quality gain or an optimal answer length.",
        ],
        "dimension_patterns": DIMENSIONS, "groups": groups,
        "current_model_settings": models, "records": records,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), "inventory": result["inventory"], "groups": groups}, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
