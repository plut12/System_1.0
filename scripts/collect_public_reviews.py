"""收集 Ocean Science 预印本和公开审稿意见，保存版本与校验值供离线评测使用。

使用 backend/venv/Scripts/python.exe scripts/collect_public_reviews.py 运行。下载件缓存到 artifacts/public-review-sources，随应用提供的是可按页定位的规范化记录，全程不调用模型。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError

import pymupdf
from lxml import html

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'backend/app/modules/evaluations/data/marine_public_v1'
CACHE = ROOT / 'artifacts/public-review-sources'
PAPERS = {'sea-level': 21, 'heatwave': 417, 'drifter': 965,
          'super-resolution': 1035, 'seastar': 1109, 'cyclone': 1}


# 对下载到的原始字节计算 SHA-256，供离线题库核对来源。
def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# 优先复用已缓存的下载内容，需要时才获取远端原件。
def fetch(url: str, filename: str) -> tuple[bytes, str]:
    path = CACHE / filename
    if not path.exists():
        request = Request(url)
        for attempt in range(3):
            try:
                with urlopen(request, timeout=25) as response:
                    data = response.read()
                break
            except (TimeoutError, URLError):
                if attempt == 2:
                    raise
        if len(data) > 25_000_000:
            raise ValueError(f'Source too large: {url}')
        path.write_bytes(data)
    return path.read_bytes(), datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()


# 按页抽取 PDF 正文，使后续引用能准确对应论文页码。
def pdf_pages(data: bytes) -> list[str]:
    with pymupdf.open(stream=data, filetype='pdf') as document:
        return [' '.join(re.sub(r'[\x00-\x1f\x7f]', ' ', page.get_text()).split()) for page in document]


# 采集一篇论文的版本、正文与公开审稿材料，保留来源及校验数据。
def collect(group: str, page: int) -> dict:
    article = f'https://os.copernicus.org/articles/20/{page}/2024/'
    discussion = f'{article}os-20-{page}-2024-discussion.html'
    raw, retrieved_at = fetch(discussion, f'{group}-discussion.html')
    tree = html.fromstring(raw)
    preprint = re.search(rb'https://(?:egusphere|os)\.copernicus\.org/preprints/[^"\s]+\.pdf', raw)
    if preprint is None:
        raise ValueError(f'No discussion preprint: {discussion}')
    manuscript_url = preprint.group().decode()
    manuscript, manuscript_retrieved = fetch(manuscript_url, f'{group}-preprint.pdf')
    pages = pdf_pages(manuscript)
    # 除非另有说明，公开讨论页面的许可证覆盖该站点内容。
    if b'All site content, except where otherwise noted' not in raw or b'https://creativecommons.org/licenses/by/4.0/' not in raw:
        raise ValueError(f'Preprint licence needs manual verification: {group}')
    reviews = []
    for item in tree.xpath('//li[starts-with(@id,"RC")]'):
        ident = item.get('id')
        body = item.xpath('.//div[contains(@class,"co-notification")][1]')
        if not body:
            continue
        # 只取审稿人正文，排除嵌套在同一列表项中的作者回复。
        comment = ' '.join(body[0].text_content().split())
        citation = re.search(r'Citation: https://doi.org/10\.5194/[\w-]+-' + ident, comment)
        if citation is None:
            raise ValueError(f'No referee citation: {group}/{ident}')
        comment = comment[:citation.end()]
        supplements = sorted({url for url in body[0].xpath('.//a[contains(@href,"-supplement.pdf")]/@href')
                              if url.endswith(f'-{ident}-supplement.pdf')})
        attachments = []
        for index, url in enumerate(supplements):
            data, at = fetch(url, f'{group}-{ident}-{index}.pdf')
            attachments.append({'url': url, 'sha256': sha256(data), 'retrieved_at': at, 'pages': pdf_pages(data)})
        # 记录审稿人标识旁实际显示的署名和日期。
        heading = item.xpath('./span[contains(@class,"part-content")][1]')
        attribution = ' '.join(heading[0].text_content().split()) if heading else ident
        reviewer = re.search(r"'[^']*', (.{1,160}?, \d{2} [A-Za-z]+ \d{4})", attribution)
        if reviewer is None:
            raise ValueError(f'Reviewer attribution needs verification: {group}/{ident}')
        attribution = reviewer.group(1)
        doi_match = re.search(r'10\.5194/[\w-]+-' + ident, comment)
        if doi_match is None:
            raise ValueError(f'No referee DOI: {group}/{ident}')
        reviews.append({'id': ident, 'doi': doi_match.group(), 'url': f'https://doi.org/{doi_match.group()}',
                        'attribution': attribution, 'text': comment,
                        'text_sha256': sha256(comment.encode()), 'attachments': attachments})
    return {'id': group, 'title': tree.xpath('string(//meta[@name="citation_title"]/@content)').strip(),
            'article_url': article, 'discussion_url': discussion,
            'discussion_sha256': sha256(raw), 'retrieved_at': retrieved_at,
            'license': 'CC-BY-4.0', 'license_url': 'https://creativecommons.org/licenses/by/4.0/',
            'license_basis': 'Public discussion footer: all site content, except where otherwise noted, CC BY 4.0; check individual attachments for exceptions.',
            'manuscript': {'url': manuscript_url, 'sha256': sha256(manuscript),
                           'retrieved_at': manuscript_retrieved, 'version': 'initial discussion preprint', 'pages': pages},
            'reviews': reviews}


# 按指定论文集合运行采集，缓存原件并输出可供离线构建使用的记录。
def main() -> None:
    sys.stdout.reconfigure(encoding='utf-8')
    CACHE.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for group, page in PAPERS.items():
        record = collect(group, page)
        (OUTPUT / f'{group}.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(group, len(record['manuscript']['pages']), 'pages,', len(record['reviews']), 'reviews', flush=True)


if __name__ == '__main__':
    main()
