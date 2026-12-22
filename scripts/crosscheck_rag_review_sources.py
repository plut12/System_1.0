"""用第二份固定版本的公开评审材料交叉核对题库所引用的原文。

工具环境需要 pyarrow，应用运行时不需要。初次构建完成后运行本脚本，再次构建以将核对报告的哈希写入清单。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'backend/app/modules/evaluations/data/rag_public_v1'
CACHE = ROOT / 'artifacts/rag-review-sources/independent-iclr2024-raw.parquet'
REVISION = '259c437a57a69bd13659daf56c60c678fbfc92cf'
URL = f'https://huggingface.co/datasets/smallari/openreview-iclr2024-peer-reviews-RAW/resolve/{REVISION}/data/raw-00000-of-00001.parquet?download=true'


# 计算核对材料的 SHA-256，使交叉核查报告可定位到精确版本。
def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# 将人工整理的引文与独立固定的公开评审材料交叉比对，并记录核查结果。
def main() -> None:
    manifest = json.loads((DATA / 'manifest.json').read_text(encoding='utf-8'))
    groups = {json.loads((DATA / f'{g}.json').read_text(encoding='utf-8'))['paper_id']: g for g in manifest['sources']}
    selected = {}
    for batch in pq.ParquetFile(CACHE).iter_batches(batch_size=1024):
        for row in batch.to_pylist():
            if row['paper_id'] in groups:
                selected[groups[row['paper_id']]] = row
    cases = []
    for entry in manifest['cases']:
        row = selected[entry['source_group']]
        matches = []
        for index, review in enumerate(row['reviews']):
            for field in ('summary', 'strengths', 'weaknesses', 'questions'):
                value = review.get(field)
                if value and ' '.join(entry['review_quote'].split()) in ' '.join(value.split()):
                    matches.append({'review_index_zero_based': index, 'field': field, 'text': value,
                        'text_sha256': digest(value.encode())})
        if not matches:
            raise ValueError(f'Second-package review quote not found: {entry["case_id"]}')
        cases.append({'case_id': entry['case_id'], 'paper_id': row['paper_id'],
            'quote': entry['review_quote'], 'matches': matches})
    report = {'source_url': URL, 'revision': REVISION, 'archive_sha256': digest(CACHE.read_bytes()),
        'method': 'Exact substring after whitespace normalization; only original textual review fields; no ratings or decisions.',
        'limitation': 'Two public repackagings agree; neither authenticates the original OpenReview note or reviewed manuscript version.',
        'license': 'Original source terms; second-package reuse license not verified', 'matched_case_count': len(cases), 'cases': cases}
    (DATA / 'independent-review-crosscheck.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'matched_cases': len(cases), 'archive_sha256': report['archive_sha256']}))


if __name__ == '__main__':
    main()
