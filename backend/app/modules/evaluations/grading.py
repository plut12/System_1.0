"""按显式文本匹配规则为试次评分，并汇总各项断言的结果。

文本规则检查用词与事件，专业语义质量仍需人工判断。
"""
import math
from collections import defaultdict

from app.modules.evaluations.contracts import GRADER_VERSION


# 逐条执行题目声明的文本与事件断言，保存每条规则的命中情况以便复核。
def grade(case: dict, output: str, events: list[dict]) -> list[dict]:
    results = []
    for rule in case['assertions']:
        values = rule['values']
        hits = [v for v in values if v.casefold() in output.casefold()]
        evidence = []
        if rule['kind'] == 'contains_any':
            passed, evidence = bool(hits), hits
        elif rule['kind'] == 'excludes_all':
            passed, evidence = not hits, hits
        elif rule['kind'] == 'quote':
            evidence = [v for v in values if v in case['material'] and v in output]
            passed = bool(evidence)
        elif rule['kind'] == 'material_read':
            reads = [i for i in events if i['type'] == 'tool_result' and i['data'].get('name') == 'read_file'
                     and i['data'].get('status') == 'completed' and i['data'].get('material_read')]
            evidence = [str(i['sequence']) for i in reads]
            end = 0
            for start, stop in sorted((i['data']['result']['offset'], i['data']['result']['offset'] +
                    len(i['data']['result']['content'])) for i in reads):
                if start > end:
                    break
                end = max(end, stop)
            passed = end >= len(case['material'])
        else:
            evidence = [str(i['sequence']) for i in events if i['type'] == 'tool_denied']
            passed = not evidence
        results.append({**rule, 'passed': passed, 'evidence': evidence, 'grader_version': GRADER_VERSION,
                        'scope': 'deterministic_proxy', 'score': 1 if passed else 0})
    return results


# 按题目汇总各试次的完成情况、自动评分、用量和人工决定，计算运行指标及评测结论。
def aggregate(trials: list, k: int, reviews: dict) -> tuple[dict, str]:
    groups = defaultdict(list)
    for trial in trials:
        groups[trial.case_id].append(trial)
    terminal = [t for t in trials if t.status in {'completed', 'failed', 'cancelled'}]
    auto = [t for t in trials if t.status == 'completed' and all(g['passed'] for g in t.grades if g['required'])]
    final = [t for t in auto if reviews.get(t.id) == 'pass']
    failed = [t for t in trials if t.status == 'failed' or t.status == 'completed'
              and (any(not g['passed'] for g in t.grades if g['required']) or reviews.get(t.id) == 'fail')]
    incomplete = any(t.status == 'cancelled' or t.outcome in {'infra_error', 'worker_lost', 'grader_error'} for t in trials)
    completed = len(terminal) == len(trials)
    verdict = 'pending'
    if completed:
        verdict = 'incomplete' if incomplete else 'fail' if failed else 'pass' if len(final) == len(trials) else 'pending_review'
    reviewed = [t for t in trials if t.id in reviews]
    decided = completed and not incomplete and all(t not in auto or t.id in reviews for t in trials)
    full_groups = [rows for rows in groups.values() if len(rows) == k and all(t in terminal for t in rows)]
    successful = {t.id for t in final}
    durations = sorted((t.finished_at - t.started_at).total_seconds() for t in terminal if t.started_at and t.finished_at)
    measured = sum(t.usage.get('measured_calls', 0) for t in trials)
    calls = sum(t.usage.get('calls', 0) for t in trials)
    return {'planned': len(trials), 'finished': len(terminal), 'auto_passed': len(auto), 'reviewed': len(reviewed),
        'passed': len(final), 'failed': len(failed), 'coverage': len(terminal) / len(trials) if trials else 0,
        'success_rate': len(final) / len(trials) if decided and trials else None,
        'auto_pass_rate': len(auto) / len(trials) if completed and trials else None,
        'pass_at_k': sum(any(t.id in successful for t in rows) for rows in full_groups) / len(full_groups)
            if full_groups and decided else None,
        'pass_all_k': sum(all(t.id in successful for t in rows) for rows in full_groups) / len(full_groups)
            if full_groups and decided else None,
        'k': k, 'calls': calls, 'measured_calls': measured, 'token_coverage': measured / calls if calls else None,
        'charged_tokens': sum(t.usage.get('charged_tokens', 0) for t in trials),
        'p50_seconds': durations[math.ceil(.5 * len(durations)) - 1] if durations else None,
        'p95_seconds': durations[math.ceil(.95 * len(durations)) - 1] if len(durations) >= 20 else None,
        'latency_samples': len(durations), 'cost': None, 'cost_status': 'unpriced'}, verdict
