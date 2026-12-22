"""比较成对生成探测的指标，汇总回答篇幅与结构的变化。

对比报告不复制回答原文或证据内容。
"""
import argparse
import json
from pathlib import Path
import re

from analyze_answer_richness import metrics

ROOT = Path(__file__).resolve().parents[1]


# 按同一用例配对两组探测结果，汇总回答结构指标的差异。
def compare(directory: Path) -> dict:
    rows = []
    for before_file in sorted(directory.glob('before-*.json')):
        after_file = directory / before_file.name.replace('before-', 'after-', 1)
        if not after_file.exists():
            continue
        pair = [json.loads(path.read_text(encoding='utf-8')) for path in (before_file, after_file)]
        before, after = pair
        if before['question'] != after['question'] or before['model'] != after['model']:
            raise ValueError(f"Unmatched question or model: {before['case']}")
        row = {'case': before['case'], 'model': before['model']}
        for item in pair:
            rag = item['rag']
            candidates = rag.get('candidates', [])
            provided = {source['n'] for source in candidates}
            prose = re.sub(r'```[^\n]*\n.*?(?:```|\Z)', '', item['answer'], flags=re.S)
            prose = re.sub(r'`[^`\n]*`', '', prose)
            mentioned = {int(n) for n in re.findall(r'(?<!!)\[(\d{1,3})\](?!\()', prose)} if rag else set()
            row[item['variant']] = {
                **metrics(item['answer']), 'seconds': item['seconds'],
                'input_estimate': item['input_estimate'],
                'finish_reason': item['result'].get('finish_reason'),
                'input_tokens': item['result'].get('diagnostics', {}).get('input_tokens'),
                'output_tokens': item['result'].get('diagnostics', {}).get('output_tokens'),
                'evidence_count': len(candidates),
                'evidence_characters': sum(len(source['text']) for source in candidates),
                'query_context_added': rag.get('query_context_added'),
                'document_count': len({source['document_id'] for source in candidates}),
                'valid_citation_numbers': sorted(mentioned & provided),
                'invalid_citation_numbers': sorted(mentioned - provided) if candidates else [],
                'degraded': rag.get('degraded'),
            }
        rows.append(row)
    return {'method': 'one_sample_per_case_variant_same_model_settings_not_statistical_significance',
            'metric_limitations': 'Structural and keyword proxies are not semantic completeness or factuality scores. Citation counts exclude grouped [1,2] syntax.',
            'pairs': rows}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path, default=ROOT / 'artifacts/answer-richness')
    parser.add_argument('--output', type=Path, default=ROOT / 'docs/answer-richness-2026-11-16/comparison.json')
    args = parser.parse_args()
    result = compare(args.artifacts)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'pairs': len(result['pairs']), 'output': str(args.output)}))
