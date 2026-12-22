"""验证分页读取会复用文件解析缓存，同时每次下载仍检查当前权限与文件状态。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import io
from threading import Barrier, Event, Lock
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.integrations.models import ModelCallError
from app.modules.agents import task_files
from app.modules.agents.parsed_file_cache import ParsedText, ParsedTextCache
from app.modules.rag import parsing


# 组装文件元数据、对象存储与解析器替身，分别统计授权、下载和解析。
@pytest.fixture
def file_reader(monkeypatch):
    data = ('first paragraph.\n\nsecond paragraph.' * 30).encode()
    org, owner, ident = UUID(int=1), UUID(int=2), UUID(int=3)
    file = SimpleNamespace(id=ident, org_id=org, owner_id=owner, status='ready', in_file_space=True,
        custodian_kb_id=None, knowledge_dependencies=[], name='sample.txt',
        bucket='synthetic', object_key='sample', sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
    settings = SimpleNamespace(max_upload_bytes=10000, rag_max_pages=100, rag_max_characters=10000)
    state = SimpleNamespace(data=data, file=file, snapshot={'org_id': org, 'owner_id': owner},
        settings=settings, counts={'metadata': 0, 'download': 0, 'parse': 0, 'closed': 0, 'released': 0},
        parse_error=False, download_barrier=None, parse_started=None, parse_release=None)
    count_lock = Lock()
    # 在锁内更新操作计数，使并发读取的断言可靠。
    def count(name):
        with count_lock:
            state.counts[name] += 1
    class DB:
        # 统计元数据读取，并仅为当前文件返回对应记录。
        def get(self, cls, key):
            count('metadata')
            return state.file if key == state.file.id else None
    # 为读取路径提供可用作事务上下文的测试会话。
    @contextmanager
    def begin():
        yield DB()
    class Response(io.BytesIO):
        # 首次关闭响应时记录一次关闭，再调用原始流的关闭逻辑。
        def close(self):
            if not self.closed:
                count('closed')
            super().close()
        # 记录连接归还，以检查下载路径的资源清理。
        def release_conn(self):
            count('released')
    class Storage:
        # 统计对象下载并按需同步不同读取请求，返回可控文件内容。
        def get_object(self, *_):
            count('download')
            if state.download_barrier:
                state.download_barrier.wait(timeout=5)
            return Response(state.data)
    original_parse = parsing.parse_document
    # 统计实际解析次数并发出启动信号，供验证并发复用。
    def parse(*args):
        count('parse')
        if state.parse_started:
            state.parse_started.set()
        if state.parse_release:
            assert state.parse_release.wait(timeout=5)
        if state.parse_error:
            raise ModelCallError('RAG_PARSE_FAILED', '文件无法入库')
        return original_parse(*args)
    monkeypatch.setattr(task_files, 'SessionFactory', SimpleNamespace(begin=begin))
    monkeypatch.setattr(task_files, 'set_memory_scope', lambda *_: None)
    monkeypatch.setattr(task_files, 'object_storage', lambda: Storage())
    monkeypatch.setattr(task_files, 'get_settings', lambda: settings)
    monkeypatch.setattr(parsing, 'get_settings', lambda: settings)
    monkeypatch.setattr(task_files, 'parse_document', parse)
    monkeypatch.setattr(task_files, '_parsed_texts', ParsedTextCache())
    state.read = lambda **kwargs: task_files.read(state.snapshot,
        {'file_id': str(state.file.id), 'offset': 0, 'max_characters': 100, **kwargs})
    return state


# 验证分页读取复用解析结果，每次下载仍重新授权并验证文件。
def test_paged_reads_reuse_extraction_but_reauthorize_and_verify_every_download(file_reader):
    reader = file_reader
    first = reader.read()
    second = reader.read(offset=first['next_offset'])
    whole = reader.read(max_characters=10000)
    assert first['content'] + second['content'] == whole['content'][:200]
    assert first['content'].startswith('[段落 1]\n')
    assert first['total_characters'] == second['total_characters'] == len(whole['content'])
    assert first['page_count'] == second['page_count'] == 0
    assert first['sha256'] == second['sha256'] == reader.file.sha256
    assert whole['next_offset'] is None and whole['truncated'] is False
    assert reader.counts == {'metadata': 3, 'download': 3, 'parse': 1, 'closed': 3, 'released': 3}


# 验证已有解析缓存不能绕过当前文件可读性判断。
@pytest.mark.parametrize('field,value', [
    ('status', 'deleted'), ('owner_id', UUID(int=9)), ('org_id', UUID(int=9)),
    ('custodian_kb_id', UUID(int=9)), ('knowledge_dependencies', ['revoked']),
])
def test_cached_text_cannot_bypass_current_file_eligibility(file_reader, field, value):
    file_reader.read()
    setattr(file_reader.file, field, value)
    with pytest.raises(ModelCallError) as error:
        file_reader.read()
    assert error.value.code == 'TASK_FILE_UNAVAILABLE'
    assert file_reader.counts['download'] == file_reader.counts['parse'] == 1


# 验证命中缓存时仍拒绝损坏或超过上限的当前对象。
@pytest.mark.parametrize('corruption', ['same_length', 'shorter', 'oversized'])
def test_cache_hit_still_rejects_corrupt_or_oversized_current_objects(file_reader, corruption):
    file_reader.read()
    if corruption == 'same_length':
        file_reader.data = b'x' * len(file_reader.data)
    elif corruption == 'shorter':
        file_reader.data = file_reader.data[:-1]
    else:
        file_reader.data = b'x' * (file_reader.settings.max_upload_bytes + 1)
    with pytest.raises(ModelCallError) as error:
        file_reader.read()
    assert error.value.code == ('TASK_FILE_TOO_LARGE' if corruption == 'oversized' else 'TASK_ATTACHMENT_UNAVAILABLE')
    assert file_reader.counts['parse'] == 1
    assert file_reader.counts['closed'] == file_reader.counts['released'] == 2


# 验证文件版本变化后不会复用旧版解析文本。
def test_new_file_version_does_not_reuse_old_extraction(file_reader):
    before = file_reader.read()
    file_reader.data = b'new document text'
    file_reader.file.sha256 = hashlib.sha256(file_reader.data).hexdigest()
    file_reader.file.size_bytes = len(file_reader.data)
    after = file_reader.read()
    assert after['content'] != before['content']
    assert 'new document text' in after['content']
    assert after['sha256'] != before['sha256']
    assert file_reader.counts['parse'] == 2


# 验证旧元数据缺少哈希时按实际字节处理，不声称已验证登记哈希。
def test_hashless_legacy_metadata_uses_actual_bytes_without_claiming_a_verified_hash(file_reader):
    file_reader.file.sha256 = None
    before = file_reader.read()
    file_reader.data = b'x' * len(file_reader.data)
    after = file_reader.read()
    assert before['sha256'] is after['sha256'] is None
    assert before['content'] != after['content']
    assert file_reader.counts['parse'] == 2


# 验证相同字节按身份、格式及解析策略隔离缓存。
@pytest.mark.parametrize('boundary', ['org', 'owner', 'file', 'suffix', 'pages', 'characters', 'parser_version'])
def test_same_bytes_are_isolated_by_identity_format_and_parser_policy(file_reader, monkeypatch, boundary):
    file_reader.read()
    if boundary in ('org', 'owner'):
        field = boundary + '_id'
        file_reader.snapshot[field] = UUID(int=9)
        setattr(file_reader.file, field, UUID(int=9))
    elif boundary == 'file':
        file_reader.file.id = UUID(int=9)
    elif boundary == 'suffix':
        file_reader.file.name = 'sample.md'
    elif boundary == 'pages':
        file_reader.settings.rag_max_pages += 1
    elif boundary == 'characters':
        file_reader.settings.rag_max_characters += 1
    else:
        monkeypatch.setattr(task_files, '_PARSED_TEXT_VERSION', 2)
    file_reader.read()
    assert file_reader.counts['parse'] == 2


# 验证解析失败不写缓存，且保留既有的公开错误映射。
def test_failed_parses_are_not_cached_and_keep_public_error_mapping(file_reader):
    file_reader.parse_error = True
    for _ in range(2):
        with pytest.raises(ModelCallError) as error:
            file_reader.read()
        assert error.value.code == 'TASK_FILE_PARSE_FAILED'
        assert '读取' in error.value.message and '入库' not in error.value.message
    file_reader.parse_error = False
    file_reader.read()
    assert file_reader.counts['parse'] == 3


# 验证命中缓存后仍校验读取区间。
def test_cached_extraction_preserves_range_errors(file_reader):
    value = file_reader.read()
    with pytest.raises(ModelCallError) as error:
        file_reader.read(offset=value['total_characters'])
    assert error.value.code == 'TASK_FILE_RANGE'
    assert file_reader.counts['parse'] == 1


# 验证并发读取各自完成检查后仅共享解析工作。
def test_concurrent_reads_share_only_extraction_after_individual_checks(file_reader):
    reader = file_reader
    reader.download_barrier = Barrier(4)
    reader.parse_started, reader.parse_release = Event(), Event()
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(reader.read, offset=index * 100) for index in range(4)]
        assert reader.parse_started.wait(timeout=5)
        reader.parse_release.set()
        values = [future.result(timeout=5) for future in futures]
    assert [value['offset'] for value in values] == [0, 100, 200, 300]
    assert reader.counts == {'metadata': 4, 'download': 4, 'parse': 1, 'closed': 4, 'released': 4}


# 验证缓存命中不会延长既定过期时间。
def test_cache_expires_without_extending_ttl_on_hits():
    now, calls = [0.0], []
    cache = ParsedTextCache(ttl_seconds=5, clock=lambda: now[0])
    # 记录实际解析次数并返回固定文本，以辨别过期后是否重新解析。
    def parse():
        calls.append(1)
        return ParsedText('value', 1)
    cache.get_or_parse(('file',), parse)
    now[0] = 4
    cache.get_or_parse(('file',), parse)
    now[0] = 5
    cache.get_or_parse(('file',), parse)
    assert len(calls) == 2


# 验证到达条目上限时淘汰最久未使用的结果。
def test_entry_limit_evicts_least_recently_used_results():
    calls = []
    cache = ParsedTextCache(max_entries=2)
    # 按键读取缓存，并记录哪些键真正触发解析。
    def read(key):
        return cache.get_or_parse((key,), lambda: (calls.append(key), ParsedText(key, 1))[1])
    for key in ('a', 'b', 'a', 'c', 'a', 'b'):
        read(key)
    assert calls == ['a', 'b', 'c', 'b']


# 验证总字节和单条上限只影响缓存保留，不改变解析输出。
def test_total_bytes_and_single_entry_limits_do_not_change_output():
    calls = []
    cache = ParsedTextCache(max_bytes=3000, max_item_bytes=3000)
    value = ParsedText('x' * 1500, 2)
    # 为指定键提供解析结果，同时记录未命中时的实际解析。
    def read(key):
        return cache.get_or_parse((key,), lambda: (calls.append(key), value)[1])
    assert read('a') == read('b') == read('a') == value
    assert calls == ['a', 'b', 'a'], 'byte budget must evict even below the entry limit'
    too_small = ParsedTextCache(max_item_bytes=1000)
    for _ in range(2):
        assert too_small.get_or_parse(('large',), lambda: (calls.append('large'), value)[1]) == value
    assert calls[-2:] == ['large', 'large']
