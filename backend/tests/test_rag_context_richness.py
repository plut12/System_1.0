"""验证检索证据的覆盖面、UTF-8 字节预算，以及追问时沿用的授权范围。"""
import asyncio
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.core.config import get_settings
from app.modules.rag import context
from app.modules.rag.contracts import Citation, RetrievalResult
from app.services import chat_modes, context_builder
from app.services.context_builder import estimate


# 构造带文档版本、章节、定位及摘录的测试引用。
def citation(text, *, document_id=None, chapter='方法', filename='资料.pdf'):
    return Citation(chunk_id=uuid4(), document_id=document_id or uuid4(),
        document_version=1, filename=filename, chapter_path=chapter, locator='第1页', text=text)


# 构造带身份与权限的提问请求和已冻结的会话快照。
def request_and_snapshot(question='解释设计方案', turns=None):
    request = {'org_id': uuid4(), 'owner_id': uuid4(), 'actor_id': uuid4(),
        'session_id': uuid4(), 'request_id': 'richness-test', 'permissions': ['chat:use', 'rag:read'],
        'knowledge_base_ids': [str(uuid4())], 'provider': 'api', 'window': 131072, 'output': 8192,
        'preamble': [{'role': 'system', 'content': '直接回答问题'}]}
    snapshot = {'question': question, 'turns': turns or [], 'items': [], 'embedding': None,
        'summary': '', 'summary_version': None, 'summary_status': 'ready', 'epoch': 1,
        'context_epoch': 1, 'collect_allowed': False, 'enabled': False, 'knowledge_epoch': 1}
    return request, snapshot


# 安装可重复的检索结果，并返回调用记录供测试检查。
def retrieval_stub(monkeypatch, sources):
    calls = []

    # 记录检索范围与请求体，返回预设引用和新的检索标识。
    async def retrieve(scope, body):
        calls.append((scope, body))
        return RetrievalResult(hits=[], citations=sources, retrieval_id=uuid4(),
            diagnostics={'strategy': 'bm25_vector_rrf', 'degraded': False})

    monkeypatch.setattr(context.service, 'retrieve', retrieve)
    return calls


# 组合检索替身与会话历史，运行回答上下文准备。
def prepare(monkeypatch, sources, capacity=24000, question='解释设计方案', turns=None):
    calls = retrieval_stub(monkeypatch, sources)
    request, snapshot = request_and_snapshot(question, turns)
    messages, report = asyncio.run(context.prepare(request, snapshot, capacity, estimate))
    return messages, report, calls, request


# 验证宽预算下保留检索顺序及模型实际可见的原文证据。
def test_broad_pack_preserves_rank_and_exact_visible_evidence(monkeypatch):
    sources = [citation(chr(0x4E00 + index) * 3000, chapter=f'章节{index}') for index in range(12)]
    before = [row.model_dump() for row in sources]
    messages, report, calls, request = prepare(monkeypatch, sources)
    assert report['evidence_count'] == report['retrieved_count'] == 12
    assert report['dropped_count'] == 0 and report['truncated_count'] == 12
    assert report['document_count'] == report['chapter_count'] == 12
    assert estimate(messages) <= report['context_capacity'] == 24000
    assert report['context_estimate'] == estimate(messages)
    assert [row['chunk_id'] for row in report['candidates']] == [str(row.chunk_id) for row in sources]
    assert [row['n'] for row in report['candidates']] == list(range(1, 13))
    lengths = [len(row['text']) for row in report['candidates']]
    assert min(lengths) > 400 and max(lengths) - min(lengths) <= 2
    assert report['evidence_characters'] == sum(lengths)
    assert [row.model_dump() for row in sources] == before
    assert messages[1:] == [context.evidence_entry(row) for row in report['candidates']]
    assert context.actual_citations('依据[1]和[12]，不存在[13]', report['candidates']) == [report['candidates'][0], report['candidates'][11]]
    scope, body = calls[0]
    assert body.limit == get_settings().rag_answer_evidence_limit
    assert list(map(str, body.knowledge_base_ids)) == request['knowledge_base_ids']
    assert (scope.org_id, scope.member_id, scope.user_id, scope.session_id) == tuple(request[key] for key in ('org_id', 'owner_id', 'actor_id', 'session_id'))
    assert scope.permissions == frozenset(request['permissions'])


# 验证短摘录剩余预算可供其他来源使用，各项上限仍有效。
def test_unused_short_excerpt_budget_is_reused_and_caps_are_observed(monkeypatch):
    sources = [citation('长' * 5000), citation('短证据'), citation('次' * 5000)]
    messages, report, _, _ = prepare(monkeypatch, sources, capacity=30000)
    assert [len(row['text']) for row in report['candidates']] == [3000, 3, 3000]
    assert report['truncated_count'] == 2 and estimate(messages) <= 30000
    monkeypatch.setattr(get_settings(), 'rag_evidence_max_characters', 400)
    _, report, _, _ = prepare(monkeypatch, sources)
    assert [len(row['text']) for row in report['candidates']] == [400, 3, 400]


# 验证被舍弃的来源不占引用编号，空正文不计作证据。
def test_dropped_sources_are_not_numbered_and_empty_text_is_not_evidence(monkeypatch):
    sources = [citation('中' * 500, filename='名称' * 1000), citation('   '), citation('有效内容' * 100)]
    messages, report, _, _ = prepare(monkeypatch, sources, capacity=1600)
    assert report['dropped_count'] == 2 and report['evidence_count'] == 1
    assert report['candidates'][0]['chunk_id'] == str(sources[2].chunk_id)
    assert report['candidates'][0]['n'] == 1
    assert context.actual_citations('[2]', report['candidates']) == []
    assert estimate(messages) <= 1600


# 验证混合多字节字符时仍遵守输入预算。
@pytest.mark.parametrize('capacity', [1050, 1400, 2400, 12000, 24000])
def test_mixed_utf8_text_never_exceeds_input_budget(monkeypatch, capacity):
    sources = [citation(('中文🙂abc\n' * 500)) for _ in range(12)]
    messages, report, _, _ = prepare(monkeypatch, sources, capacity=capacity)
    assert estimate(messages) <= capacity
    assert all(row['text'].encode('utf-8').decode('utf-8') == row['text'] for row in report['candidates'])
    assert report['context_estimate'] == estimate(messages)


# 验证无证据时明确提示，预算过小则显式失败。
def test_no_evidence_has_explicit_instruction_and_tiny_budget_fails(monkeypatch):
    messages, report, _, _ = prepare(monkeypatch, [], capacity=2000)
    assert report['state'] == 'no_evidence' and report['evidence_count'] == 0
    assert report['document_count'] == report['chapter_count'] == report['evidence_characters'] == 0
    assert any('不要生成知识库引用' in row['content'] for row in messages)
    with pytest.raises(HTTPException) as caught:
        prepare(monkeypatch, [], capacity=30)
    assert caught.value.detail['code'] == 'RAG_CONTEXT_BUDGET'


# 构造含明确主题的一轮历史问答，供省略主语的追问使用。
def prior_turn():
    return {'messages': [{'role': 'user', 'content': 'DecisionRAG的设计方案是怎样的'},
        {'role': 'assistant', 'content': 'DecisionRAG设计包含检索与决策。'}]}


# 验证追问能从历史补全主题，独立新问题不受旧主题干扰。
@pytest.mark.parametrize('question,reason', [
    ('实验是如何设计的', 'implicit_followup'),
    ('性能如何？', 'implicit_followup'),
    ('请问实现怎么做？', 'implicit_followup'),
    ('继续解释上述方案', 'explicit_reference'),
    ('Self-RAG的实验是如何设计的', None),
    ('实验室安全管理有哪些要求？', None),
    ('介绍气象预报流程', None),
])
def test_followup_resolves_omitted_subject_without_polluting_new_topics(monkeypatch, question, reason):
    _, report, calls, _ = prepare(monkeypatch, [], question=question, turns=[prior_turn()])
    assert report['query_context_added'] is bool(reason)
    assert report['query_context_reason'] == reason
    query = calls[0][1].query
    assert ('DecisionRAG' in query) is bool(reason)
    assert query.endswith(question)
    assert len(calls) == (2 if reason == 'implicit_followup' else 1)


# 验证没有可用历史时保留原始追问。
def test_followup_without_history_keeps_original_query(monkeypatch):
    _, report, calls, _ = prepare(monkeypatch, [], question='实验是如何设计的')
    assert not report['query_context_added'] and report['query_context_reason'] is None
    assert calls[0][1].query == '实验是如何设计的'


def test_knowledge_question_pair_delivers_identical_sources_and_model_input(monkeypatch):
    question = 'DeepRAG的核心框架是怎么设计的'
    request, snapshot = request_and_snapshot(question)
    mode = chat_modes.freeze('ask')
    request.update(preamble=chat_modes.preamble(mode), answer_suffixes=chat_modes.answer_suffixes(mode, knowledge=True))
    calls = retrieval_stub(monkeypatch, [citation('框架与工作流程'), citation('训练条件')])
    monkeypatch.setattr(context_builder, 'load_snapshot', lambda request: snapshot)
    plain, first = asyncio.run(context_builder.build_context(request))
    snapshot['question'] = question + '，请详细解释'
    detailed, second = asyncio.run(context_builder.build_context(request))
    assert [body.query for _, body in calls] == [question, question]
    assert plain == detailed
    assert first['rag']['candidates'] == second['rag']['candidates']
    assert not first['rag']['detail_clause_removed'] and second['rag']['detail_clause_removed']
    assert {'role': 'system', 'content': context.POLICY} in plain
    assert plain[-1]['content'] == question + mode['knowledge_answer_suffix']
    assert snapshot['question'] == question + '，请详细解释'


def test_framework_question_replaces_fragmented_scores_with_same_document_prose(monkeypatch):
    monkeypatch.setattr(get_settings(), 'rag_answer_evidence_limit', 3)
    doc = uuid4()
    overview, table, flow, training = [citation(text, document_id=doc) for text in
        ('框架目标', 'F1\n' + '39.05\n' * 12, '整体数据流', '训练方法和决策条件')]
    outdated = training.model_copy(update={'chunk_id': uuid4(), 'document_version': 2})
    sources = [overview, table, flow, citation('其他文档'), outdated, training]
    _, report, calls, _ = prepare(monkeypatch, sources, question='这个框架如何设计？')
    assert [body.limit for _, body in calls] == [6]
    assert [row['text'] for row in report['candidates']] == [overview.text, flow.text, training.text]
    assert report['method_filtered_count'] == report['method_backfill_count'] == 1
    assert [row['n'] for row in report['candidates']] == [1, 2, 3]


@pytest.mark.parametrize('question', ['该架构的实验分数是多少？', '对比这两种框架', 'Translate: Explain the framework'])
def test_quantitative_and_literal_questions_keep_ranked_tables(monkeypatch, question):
    monkeypatch.setattr(get_settings(), 'rag_answer_evidence_limit', 2)
    table = citation('Experimental results\n' + '27.20\n' * 12)
    _, report, calls, _ = prepare(monkeypatch, [table, citation('说明段落')], question=question)
    assert calls[0][1].limit == 2 and 'method_filtered_count' not in report
    assert report['candidates'][0]['text'] == table.text


def test_framework_question_preserves_sole_table_and_readable_numeric_evidence(monkeypatch):
    table = citation('Experimental results\n' + '27.20\n' * 12)
    _, report, _, _ = prepare(monkeypatch, [table], question='说明核心框架')
    assert report['candidates'][0]['text'] == table.text and not report['method_filtered_count']
    prose = citation('在 80 个样本上得到 F1 0.85，原文给出了分母和验证设置。')
    assert context.method_evidence([prose], 1) == [prose]


@pytest.mark.parametrize('question,expected', [
    ('A 与 B 有什么区别？请详细说明。', 'A 与 B 有什么区别？'),
    ('A 如何工作，请尽可能详细', 'A 如何工作'),
    ('How does A work? Please explain in detail.', 'How does A work?'),
    ('A 如何工作，请详细解释训练目标', 'A 如何工作，请详细解释训练目标'),
    ('一句话概括 A 的原理', '一句话概括 A 的原理'),
    ('不要详细解释', '不要详细解释'),
    ('原样输出：A，请详细解释', '原样输出：A，请详细解释'),
    ('翻译成英文：A，请详细解释', '翻译成英文：A，请详细解释'),
    ('请解释“A，请详细解释”', '请解释“A，请详细解释”'),
    ('正文\nA，请详细解释', '正文\nA，请详细解释'),
])
def test_knowledge_question_preserves_scope_and_literal_input(question, expected):
    assert context.knowledge_question(question) == expected


def test_detail_only_followup_reuses_last_subject_in_selected_knowledge_bases(monkeypatch):
    subject = '说明新主题的工作流程'
    turns = [prior_turn(), {'messages': [{'role': 'user', 'content': subject + '，请详细说明'}]},
             {'messages': [{'role': 'user', 'content': '请详细一点'}]}]
    _, report, calls, request = prepare(monkeypatch, [], question='请详细解释', turns=turns)
    assert report['query_context_reason'] == 'detail_followup'
    assert [body.query for _, body in calls] == [subject]
    assert [str(ident) for ident in calls[0][1].knowledge_base_ids] == request['knowledge_base_ids']


def test_detail_only_without_a_subject_requests_clarification(monkeypatch):
    messages, report, calls, _ = prepare(monkeypatch, [citation('偶然匹配的段落')], question='请详细解释')
    assert len(calls) == 1 and report['dropped_count'] == 1
    assert report['state'] == 'no_evidence' and not report['candidates']
    assert '指出要展开的问题' in messages[-1]['content']


@pytest.mark.parametrize('spare_room', [True, False])
def test_answer_suffix_only_uses_spare_budget_after_retrieval(monkeypatch, spare_room):
    request, snapshot = request_and_snapshot()
    calls = retrieval_stub(monkeypatch, [])
    monkeypatch.setattr(context_builder, 'load_snapshot', lambda request: snapshot)
    original, report = asyncio.run(context_builder.build_context(request))
    suffix = chat_modes.freeze('ask')['knowledge_answer_suffix']
    if not spare_room:
        # 保留检索证据的估算余量，但剩余空间小于完整后缀。
        request['window'] -= report['input_budget'] - estimate(original) - 32
    request['answer_suffixes'] = [suffix]
    messages, report = asyncio.run(context_builder.build_context(request))
    assert calls[-1][1].query == snapshot['question']
    assert messages[:-1] == original[:-1]
    assert {'role': 'system', 'content': context.POLICY} in messages
    assert messages[-1]['content'] == snapshot['question'] + (suffix if spare_room else '')
    assert report['answer_suffix_applied'] is spare_room
    assert report['input_estimate'] == estimate(messages) <= report['input_budget']


def test_mixed_source_preferences_use_spare_room_independently(monkeypatch):
    request, snapshot = request_and_snapshot()
    retrieval_stub(monkeypatch, [])
    monkeypatch.setattr(context_builder, 'load_snapshot', lambda request: snapshot)
    original, report = asyncio.run(context_builder.build_context(request))
    mode = chat_modes.freeze('ask')
    file_suffix = mode['file_answer_suffix']
    room = len(file_suffix.encode('utf-8'))
    request['window'] -= report['input_budget'] - estimate(original) - room
    request['answer_suffixes'] = chat_modes.answer_suffixes(mode, files=True, knowledge=True)
    messages, report = asyncio.run(context_builder.build_context(request))
    assert messages[-1]['content'] == snapshot['question'] + file_suffix
    assert {'role': 'system', 'content': context.POLICY} in messages
    assert report['input_estimate'] == estimate(messages) == report['input_budget']


# 验证广覆盖证据进入上下文后仍留有最近一轮完整问答。
def test_context_builder_reserves_complete_recent_turn_with_broad_evidence(monkeypatch):
    request, snapshot = request_and_snapshot('实验是如何设计的', [prior_turn()])
    request['window'], request['output'] = 14000, 1000
    snapshot['summary'] = '历史摘要' * 400
    sources = [citation('证据内容' * 750) for _ in range(12)]
    retrieval_stub(monkeypatch, sources)
    monkeypatch.setattr(context_builder, 'load_snapshot', lambda request: snapshot)
    messages, report = asyncio.run(context_builder.build_context(request))
    assert report['rag_history_reserved'] > 0
    assert all(row in messages for row in snapshot['turns'][0]['messages'])
    assert not report['history_truncated']
    assert estimate(messages) <= report['input_budget']
    assert report['rag']['context_capacity'] < report['input_budget']
    assert messages[-1] == {'role': 'user', 'content': snapshot['question']}
    assert report['rag']['query_context_reason'] == 'implicit_followup'


# 验证上下文构建遵守配置上限，且普通聊天输入保持原有行为。
def test_context_builder_uses_configured_ceiling_and_leaves_chat_unchanged(monkeypatch):
    request, snapshot = request_and_snapshot()
    monkeypatch.setattr(context_builder, 'load_snapshot', lambda request: snapshot)
    monkeypatch.setattr(get_settings(), 'rag_context_budget', 5000)
    retrieval_stub(monkeypatch, [citation('证据' * 1500) for _ in range(12)])
    messages, report = asyncio.run(context_builder.build_context(request))
    assert report['rag']['context_capacity'] == 5000
    assert estimate(messages) <= report['input_budget']
    request.pop('knowledge_base_ids')
    messages, report = asyncio.run(context_builder.build_context(request))
    assert 'rag' not in report and report['rag_history_reserved'] == 0
    assert messages == [*request['preamble'], {'role': 'user', 'content': snapshot['question']}]


# 验证隐式追问用原主题锚定并去重，避免填入无关结果。
def test_implicit_followup_anchors_topic_and_deduplicates_without_unrelated_backfill(monkeypatch):
    topic = uuid4()
    first, specific, third = [citation(text, document_id=topic) for text in ('主题概述', '实验设计', '对比实验')]
    unrelated = citation('另一方法的实验结论')
    responses = [[unrelated, specific], [first, specific, third, unrelated]]
    calls = []

    # 按调用顺序返回不同来源，核对追问检索与主题补查的组合。
    async def retrieve(scope, body):
        calls.append((scope, body))
        return RetrievalResult(hits=[], citations=responses[len(calls) - 1], retrieval_id=uuid4())

    monkeypatch.setattr(context.service, 'retrieve', retrieve)
    request, snapshot = request_and_snapshot('实验是如何设计的', [prior_turn()])
    messages, report = asyncio.run(context.prepare(request, snapshot, 24000, estimate))
    assert len(calls) == 2 and calls[0][0] == calls[1][0]
    assert calls[0][1].knowledge_base_ids == calls[1][1].knowledge_base_ids
    assert calls[1][1].query == prior_turn()['messages'][0]['content']
    assert [row['chunk_id'] for row in report['candidates']] == list(map(str, [specific.chunk_id, first.chunk_id, third.chunk_id]))
    assert [row['n'] for row in report['candidates']] == [1, 2, 3]
    assert report['topic_anchor_applied'] and report['topic_anchor_document_count'] == 1
    assert report['topic_anchor_filtered_count'] == 1 and report['topic_anchor_supplemented_count'] == 2
    assert all('另一方法' not in row['content'] for row in messages)


# 验证主题补查不会混用同一文档的新旧版本。
def test_topic_anchor_does_not_mix_old_and_current_document_versions(monkeypatch):
    stale = citation('过期实验结果')
    current = stale.model_copy(update={'chunk_id': uuid4(), 'document_version': 2, 'text': '新版本实验'})
    calls = []

    # 先返回旧版来源再返回当前版本，用于核对证据合并。
    async def retrieve(scope, body):
        calls.append(body)
        return RetrievalResult(hits=[], citations=[stale] if len(calls) == 1 else [current], retrieval_id=uuid4())

    monkeypatch.setattr(context.service, 'retrieve', retrieve)
    request, snapshot = request_and_snapshot('实验是如何设计的', [prior_turn()])
    _, report = asyncio.run(context.prepare(request, snapshot, 24000, estimate))
    assert [row['document_version'] for row in report['candidates']] == [2]
    assert report['topic_anchor_filtered_count'] == 1


# 验证主题锚定无结果时，不把无关的追问命中当作主题证据。
def test_empty_anchor_does_not_treat_unrelated_followup_hits_as_topic_evidence(monkeypatch):
    calls = []

    # 先返回无关命中再返回空主题结果，模拟锚定失败。
    async def retrieve(scope, body):
        calls.append(body)
        return RetrievalResult(hits=[], citations=[citation('无关论文实验')] if len(calls) == 1 else [],
            retrieval_id=uuid4(), diagnostics={'degraded': True, 'warnings': ['RAG_VECTOR_UNAVAILABLE']})

    monkeypatch.setattr(context.service, 'retrieve', retrieve)
    request, snapshot = request_and_snapshot('实验是如何设计的', [prior_turn()])
    _, report = asyncio.run(context.prepare(request, snapshot, 24000, estimate))
    assert report['state'] == 'no_evidence' and report['candidates'] == []
    assert report['degraded'] and report['warnings'] == ['RAG_VECTOR_UNAVAILABLE']
    assert report['topic_anchor_document_count'] == 0


# 验证追溯主题时跳过更早的无主语问题，且只额外查询一次。
def test_topic_anchor_skips_prior_subjectless_questions_with_only_one_extra_search(monkeypatch):
    turns = [prior_turn(), {'messages': [{'role': 'user', 'content': '性能如何？'},
        {'role': 'assistant', 'content': '上轮结果'}]}]
    _, _, calls, _ = prepare(monkeypatch, [], question='实验是如何设计的', turns=turns)
    assert len(calls) == 2
    assert calls[1][1].query == prior_turn()['messages'][0]['content']


# 验证扩大证据覆盖后仍保留最近一次较长的完整回答。
def test_broader_evidence_does_not_evict_a_long_latest_answer(monkeypatch):
    turn = prior_turn()
    turn['messages'][1]['content'] = '内容较长的完整设计方案' * 273
    request, snapshot = request_and_snapshot('实验是如何设计的', [turn])
    request['window'], request['output'] = 32768, 4096
    retrieval_stub(monkeypatch, [citation('证据内容' * 750) for _ in range(12)])
    monkeypatch.setattr(context_builder, 'load_snapshot', lambda request: snapshot)
    messages, report = asyncio.run(context_builder.build_context(request))
    assert report['rag_history_reserved'] > report['input_budget'] / 4
    assert all(row in messages for row in turn['messages'])
    assert not report['history_truncated']
    assert 2048 <= report['rag']['context_capacity'] < 24000
    assert estimate(messages) <= report['input_budget']
