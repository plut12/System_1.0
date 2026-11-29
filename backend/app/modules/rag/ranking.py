"""旧 BM25/RRF 算法的纯逻辑适配，不依赖全局数据库或 LangChain。"""
import re
import unicodedata
import sys
from collections import OrderedDict
from threading import Lock

STOPWORDS = {'的', '了', '有', '吗', '呢', '如何', '什么', '哪些', '请', '介绍', '说明', '告诉', '这个', '那个', '一下'}
_indexes, _index_lock = OrderedDict(), Lock()
_build_lock = Lock()


def _size(value, seen=None) -> int:
    """估算保留的 Python 容器和字符串大小，共享对象只计算一次。"""
    seen = set() if seen is None else seen
    if id(value) in seen:
        return 0
    seen.add(id(value))
    total = sys.getsizeof(value)
    if isinstance(value, dict):
        total += sum(_size(k, seen) + _size(v, seen) for k, v in value.items())
    elif isinstance(value, (tuple, list, set)):
        total += sum(_size(item, seen) for item in value)
    return total


# 返回关键词索引缓存的条目和容量统计，供诊断内存使用。
def cache_info() -> dict:
    with _index_lock:
        return {'indexes': len(_indexes), 'bytes': sum(entry[1] for entry in _indexes.values())}


# 统一全半角和大小写并切分中文、字母及数字，为语料和查询生成一致的检索词。
def tokenize(text: str) -> list[str]:
    import jieba
    values = []
    for word in re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', text).casefold()):
        parts = jieba.lcut(word) if re.search(r'[\u3400-\u9fff]', word) else [word]
        values.extend(part for part in parts if part.strip() and part not in STOPWORDS)
    return values


# 在当前文档集合上构建或复用 BM25 索引，并发未命中只构建一次；按匹配得分返回前若干分块。
def keyword_search(query: str, chunks: list[dict], limit: int, scope_key=None) -> list[str]:
    from rank_bm25 import BM25Okapi
    terms = tokenize(query)
    if not terms or not chunks:
        return []
    key = (scope_key, tuple(item['chunk_id'] for item in chunks)) if scope_key else None
    # 读取当前范围的缓存索引，命中后更新最近使用顺序。
    def cached():
        with _index_lock:
            entry = _indexes.get(key) if key else None
            if entry:
                _indexes.move_to_end(key)
            return entry[0] if entry else None
    model = cached()
    if model is None:
        # 相同索引的并发未命中只构建一次，限制 CPU 和内存开销。
        # 已有缓存的查询无需等待其他授权范围的索引构建。
        with _build_lock:
            model = cached()
            if model is None:
                corpus = [tokenize(item['text']) for item in chunks]
                if not any(corpus):
                    return []
                model = BM25Okapi(corpus)
                from app.core.config import get_settings
                budget = get_settings().rag_index_cache_bytes
                retained = _size((key, model.__dict__))
                if key and retained <= budget:
                    with _index_lock:
                        while _indexes and sum(entry[1] for entry in _indexes.values()) + retained > budget:
                            _indexes.popitem(last=False)
                        _indexes[key] = (model, retained)
    scores = model.get_scores(terms)
    # 小语料 IDF 可为零或负；必须按词项交集判断命中，不能补无关零分片段。
    matching = [index for index, frequencies in enumerate(model.doc_freqs) if any(term in frequencies for term in terms)]
    # 命中片段先按评分降序排列，同分时按分块标识稳定排序，避免在结果上限附近反复换位。
    matching.sort(key=lambda index: (-float(scores[index]), chunks[index]['chunk_id']))
    return [chunks[index]['chunk_id'] for index in matching[:limit]]


# 合并向量与关键词候选的名次，按分块去重并记录各自命中的通道，供后续重排。
def fuse(query: str, chunks: list[dict], vector_groups: list[list[str]], keyword: list[str]) -> list[dict]:
    by_id = {item['chunk_id']: item for item in chunks}
    scores: dict[str, float] = {}
    channels: dict[str, set[str]] = {}
    for name, weight, groups in [('vector', .6, vector_groups), ('bm25', .4, [keyword])]:
        for group in groups:
            for rank, ident in enumerate(dict.fromkeys(group), 1):
                if ident in by_id:
                    scores[ident] = scores.get(ident, 0) + weight / (60 + rank)
                    channels.setdefault(ident, set()).add(name)
    terms = set(tokenize(query))
    for ident in scores:
        if terms:
            scores[ident] += .008 * sum(term in by_id[ident]['text'].casefold() for term in terms) / len(terms)
    return [{**by_id[ident], 'score': scores[ident], 'channels': sorted(channels[ident])}
            for ident in sorted(scores, key=lambda ident: (-scores[ident], ident))]
