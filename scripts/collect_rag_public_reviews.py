"""收集指定版本的 arXiv 论文与公开镜像中的审稿原文，供构建 RAG 评审题库。

使用 backend/venv/Scripts/python.exe scripts/collect_rag_public_reviews.py 运行。仅采集公开原文，不绕过 OpenReview 的访问校验，不使用模型或镜像生成的评分标签。
"""
from __future__ import annotations

import gzip
import hashlib
import html
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pymupdf

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / 'artifacts/rag-review-sources'
OUTPUT = ROOT / 'backend/app/modules/evaluations/data/rag_public_v1'
COMMIT = '29acea11ffe83efcc84f0f4cb123ab5c0c27d72a'
MIRROR = f'https://raw.githubusercontent.com/wutaghost/LLMscore-ICLR-OpenReview/{COMMIT}'
ARCHIVES = {
    'papers': '99314fded1b0a15b50f32361639b5a3ae65f79b9d2c5efa60d8cb5f2fd5fca51',
    'reviews': '470a8806df4d843265570611806e5e9ff62aed100c86464c81b5917e5d5039e5',
}
PAPERS = {
    'self-rag': ('hSyW5go0v8', '2310.11511v1', 'development'),
    'recomp': ('mlJLVigNHp', '2310.04408v1', 'development'),
    'ra-dit': ('22OTbutug9', '2310.01352v1', 'validation'),
    'long-context': ('xw5nxFWMlo', '2310.03025v1', 'validation'),
    'raptor': ('GN921JHCRw', '2401.18059v1', 'holdout'),
    'paperqa': ('clU5xWyItb', '2312.07559v1', 'holdout'),
}


# 计算原始论文或镜像资料的内容摘要，供采集过程固定版本。
def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# 用统一的 UTF-8 格式写出规范化 JSON 数据。
def write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


# 读取已缓存的公开资料或下载并缓存原件，保留后续追溯所需信息。
def fetch(url: str, filename: str) -> tuple[bytes, str]:
    path = CACHE / filename
    if not path.exists():
        for attempt in range(3):
            try:
                response = httpx.get(url, timeout=25, follow_redirects=True)
                response.raise_for_status()
                if len(response.content) > 40_000_000:
                    raise ValueError(f'Source too large: {url}')
                path.write_bytes(response.content)
                break
            except (httpx.TimeoutException, httpx.NetworkError):
                if attempt == 2:
                    raise
    return path.read_bytes(), datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()


# 核验镜像归档的固定摘要，仅从选定论文的记录中提取原始字段。
def archive_rows(kind: str) -> dict[str, list[dict]]:
    raw, at = fetch(f'{MIRROR}/data/ICLR_2024/{kind}.jsonl.gz', f'iclr2024-{kind}.jsonl.gz')
    if digest(raw) != ARCHIVES[kind]:
        raise ValueError(f'Pinned mirror archive hash mismatch: {kind}')
    selected: dict[str, list[dict]] = {value[0]: [] for value in PAPERS.values()}
    # 仅接收原始字段；pros、cons、bias 和 expected_score 均为 AI 生成的标注。
    allowed = ('title', 'abstract', 'paper_id', 'year', 'openreview_url') if kind == 'papers' else (
        'paper_id', 'review_id', 'reviewer_id', 'review_text')
    for number, line in enumerate(gzip.decompress(raw).decode('utf-8').splitlines(), 1):
        row = json.loads(line)
        if row['paper_id'] in selected:
            selected[row['paper_id']].append({**{key: row[key] for key in allowed},
                'mirror_line': number, 'retrieved_at': at})
    return selected


# 采集指定版本的论文和评审原文，生成供离线标注使用的来源集合。
def main() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    papers, reviews = archive_rows('papers'), archive_rows('reviews')
    for name, remote in [('LICENSE', 'LICENSE'), ('dataset_card.md', 'dataset_card.md')]:
        raw, _ = fetch(f'{MIRROR}/{remote}', name)
        (OUTPUT / f'mirror-{name}').write_bytes(raw)
    for group, (ident, version, split) in PAPERS.items():
        metadata = papers[ident][0]
        url = f'https://arxiv.org/pdf/{version}'
        pdf, at = fetch(url, f'{group}-{version}.pdf')
        abstract, _ = fetch(f'https://arxiv.org/abs/{version}', f'{group}-abstract.html')
        webpage = abstract.decode('utf-8')
        license_match = re.search(r'https?://(?:creativecommons.org/licenses|arxiv.org/licenses)/[^\s"<>]+', webpage)
        if license_match is None:
            raise ValueError(f'License requires verification: {group}')
        license_url = license_match.group().replace('http://', 'https://')
        license_name = 'CC BY 4.0' if '/by/4.0/' in license_url else 'arXiv nonexclusive distribution; no blanket reuse grant'
        authors = [html.unescape(a) for a in re.findall(r'<meta name="citation_author" content="([^"]+)', webpage)]
        with pymupdf.open(stream=pdf, filetype='pdf') as document:
            pages = [' '.join(re.sub(r'[\x00-\x1f\x7f]', ' ', page.get_text()).split()) for page in document]
        records = []
        for review in reviews[ident]:
            records.append({**review, 'text_sha256': digest(review['review_text'].encode()),
                'url': metadata['openreview_url'],
                'mirror_url': f'{MIRROR}/data/ICLR_2024/reviews.jsonl.gz',
                'id_scope': 'Mirror record identifier; NOT verified as a native OpenReview note ID',
                'attribution': f"Anonymous public review (ICLR 2024), {review['reviewer_id']} (mirror-local label)"})
        paper = {'group': group, 'paper_id': ident, 'title': metadata['title'], 'authors': authors,
            'split': split, 'discussion_url': metadata['openreview_url'],
            'retrieved_at': at, 'source_access': 'public_mirror_not_live_verified',
            'version_note': 'Explicit arXiv version; identity with the OpenReview reviewed submission is unverified. '
                'The version may contain revisions after review; annotations must follow supplied evidence.',
            'manuscript': {'url': url, 'version': version, 'sha256': digest(pdf), 'pages': pages,
                'license': license_name, 'license_url': license_url,
                'license_page_sha256': digest(abstract)},
            'mirror': {'commit': COMMIT, 'url': MIRROR, 'archives_sha256': ARCHIVES,
                'paper_line': metadata['mirror_line'], 'license': 'Package CC BY 4.0; original content terms apply',
                'excluded_annotations': ['pros', 'cons', 'expected_score', 'bias', 'anonymized_items'],
                'warning': 'OpenReview challenge required; mirror records not independently authenticated. '
                    'Some records contain only later discussion updates, not a full initial review.'},
            'reviews': records}
        write_json(OUTPUT / f'{group}.json', paper)
        print(json.dumps({'group': group, 'version': version, 'pages': len(pages), 'reviews': len(records),
            'license': license_name}, ensure_ascii=False))


if __name__ == '__main__':
    main()
