"""读取随项目发布的版本化同行评审基准，供离线创建评测题库。"""
import hashlib
import json
from pathlib import Path
from typing import Literal

from app.modules.evaluations.contracts import DatasetInput

DATA_ROOT = Path(__file__).with_name('data') / 'marine_public_v1'
RAG_DATA_ROOT = Path(__file__).with_name('data') / 'rag_public_v1'


# 读取指定的本地基准数据，核对清单中的 SHA-256 后再按题库输入结构解析。
def public_review_dataset(source: Literal['marine-public', 'rag-public'] = 'marine-public') -> DatasetInput:
    root = RAG_DATA_ROOT if source == 'rag-public' else DATA_ROOT
    payload = (root / 'dataset.json').read_bytes()
    manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
    if hashlib.sha256(payload).hexdigest() != manifest['dataset_sha256']:
        raise ValueError('公开审稿题库完整性校验失败')
    return DatasetInput.model_validate_json(payload)
