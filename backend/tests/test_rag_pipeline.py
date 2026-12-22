"""真实 PostgreSQL/MinIO/Milvus 上验证移植的入库、召回和权限边界。"""
import asyncio
import math
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.models.knowledge import KnowledgeJob
from app.modules.rag import ingestion, retrieval
from app.modules.rag.context import actual_citations
from app.modules.rag.parsing import Block, parse_document
from app.modules.rag.ranking import keyword_search
from app.modules.rag.splitting import split_blocks
from app.workers import rag_worker


# 验证办公文档、文本以及扫描 PDF 的解析路径。
def test_parse_office_text_and_scanned_pdf(monkeypatch):
    from docx import Document
    from openpyxl import Workbook
    from pptx import Presentation
    import pymupdf
    assert '安全' in parse_document('文档.txt', '船舶安全\n\n检验要求'.encode('gb18030'))[0].text
    doc = Document(); doc.add_paragraph('前段'); doc.add_table(1, 1).cell(0, 0).text = '中表'; doc.add_paragraph('后段')
    stream = BytesIO(); doc.save(stream)
    assert '\n'.join(item.text for item in parse_document('a.docx', stream.getvalue())).index('中表') < '\n'.join(item.text for item in parse_document('a.docx', stream.getvalue())).index('后段')
    book = Workbook(); sheet = book.active; sheet.append(['设备', '周期']); sheet.append(['救生艇', '每月'])
    stream = BytesIO(); book.save(stream)
    assert '救生艇' in parse_document('a.xlsx', stream.getvalue())[0].text
    slides = Presentation(); slide = slides.slides.add_slide(slides.slide_layouts[1]); slide.shapes.title.text = '海工平台检验'
    stream = BytesIO(); slides.save(stream)
    assert '海工' in parse_document('a.pptx', stream.getvalue())[0].text
    pdf = pymupdf.open(); page = pdf.new_page(); page.insert_text((30, 40), 'Marine inspection requirements, monthly tests.')
    values = parse_document('a.pdf', pdf.tobytes()); assert values[0].page == 1
    from PIL import Image
    image = BytesIO(); Image.new('RGB', (40, 40), 'white').save(image, 'PNG')
    page = pdf.new_page(); page.insert_image(page.rect, stream=image.getvalue())
    monkeypatch.setattr('app.modules.rag.parsing.ocr_image', lambda value: '扫描页中的检验要求')
    assert parse_document('scan.pdf', pdf.tobytes())[-1].page == 2
    with pytest.raises(ModelCallError):
        parse_document('a.txt', b'\x00\x01\x02')
    with pytest.raises(ModelCallError):
        parse_document('a.docx', b'broken archive')


# 验证中文章节分块保留重叠，并能在小语料上使用关键词排序。
def test_chinese_sections_overlap_and_small_bm25():
    chunks = split_blocks([Block('第一章 总则\n第一条 适用海工平台。\n第二条 救生设备每月检查。', 2, '第2页')], 256, 30)
    assert any('第二条' in row['content'] and row['page'] == 2 for row in chunks)
    long = '海工平台检验。' * 300
    pieces = split_blocks([Block(long, 1, '第1页')], 256, 30)
    assert len(pieces) > 3 and max(len(item['content']) for item in pieces) <= 256
    corpus = [{'chunk_id': 'a', 'text': '救生艇每月检查'}, {'chunk_id': 'b', 'text': '推进器年度检测'}]
    assert keyword_search('救生艇', corpus, 10) == ['a']
    assert keyword_search('无关字母xyz', corpus, 10) == []
    assert actual_citations('结论[1]，还有[99]。', [{'n': 1}, {'n': 2}]) == [{'n': 1}]
    pages = split_blocks([Block('第一条 检查要求\n起始页内容。', 1, '第1页'), Block('后续页内容。' * 100, 2, '第2页')], 256, 30)
    assert any(row['page'] == 2 and row['locator'] == '第2页' for row in pages)
    assert all(len(row['content']) <= 256 for row in pages)


# 验证真实 OCR 能从样本图像提取文字。
def test_real_ocr_image():
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new('RGB', (900, 160), 'white')
    draw = ImageDraw.Draw(image)
    draw.text((24, 40), 'MARINE SAFETY 2026', fill='black', font=ImageFont.truetype('C:/Windows/Fonts/arial.ttf', 54))
    stream = BytesIO(); image.save(stream, 'PNG')
    assert 'SAFETY' in parse_document('scan.png', stream.getvalue())[0].text.upper()


# 准备组织账号、知识库、模型与工作进程，供端到端检索测试使用。
@pytest.fixture
def setup_rag(environment, monkeypatch):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    model = admin.post('/api/v1/model-configs', json={'name': '测试嵌入', 'provider': 'api', 'model_type': 'embedding',
        'base_url': 'http://127.0.0.1:19999/v1', 'model_name': 'test-' + uuid4().hex, 'max_tokens': 1024, 'context_window_tokens': 8192})
    assert model.status_code == 201, model.text
    kb = member.post('/api/v1/rag/knowledge-bases', json={'name': '海工检验', 'embedding_model_id': model.json()['id']})
    assert kb.status_code == 201, kb.text
    file = member.post('/api/v1/files', files={'file': ('规范.txt', '第一章 安全检查\n第一条 救生艇应每月进行检查，记录结果。\n第二条 推进设备每年检验。'.encode(), 'text/plain')})
    assert file.status_code == 201, file.text
    fake = lambda conn, texts: [[1., .25, .5, .1] for _ in texts]
    monkeypatch.setattr(ingestion, 'embed', fake); monkeypatch.setattr(retrieval, 'embed', fake)
    engine = create_engine(get_settings().rag_worker_database_url or get_settings().agent_worker_database_url, hide_parameters=True)
    yield environment, admin, member, kb.json(), file.json(), engine
    engine.dispose()


# 以指定请求标识提交文件入库，并核对服务端的响应。
def submit(client, kb, file, ident=None):
    response = client.post('/api/v1/rag/index-jobs', json={'knowledge_base_id': kb['id'], 'file_ids': [file['id']], 'client_request_id': ident or str(uuid4())})
    assert response.status_code == 200, response.text
    return response.json()


# 验证入库幂等、检索、重建失败与删除构成完整生命周期。
def test_real_ingest_idempotence_retrieve_rebuild_failure_and_delete(setup_rag, owner_engine, monkeypatch):
    env, admin, member, kb, file, engine = setup_rag
    request = str(uuid4()); job = submit(member, kb, file, request)
    assert submit(member, kb, file, request)['job_id'] == job['job_id']
    assert asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    status = member.get('/api/v1/rag/index-jobs/' + job['job_id']).json()
    assert status['status'] == 'succeeded', status
    response = member.post('/api/v1/rag/query', json={'query': '救生艇检查周期', 'knowledge_base_ids': [kb['id']]})
    assert response.status_code == 200, response.text
    assert response.json()['citations'][0]['filename'] == file['name']
    assert response.json()['citations'][0]['document_version'] == 1
    assert 'vector' in response.json()['citations'][0]['channels']
    assert member.get('/api/v1/files').json()['items'][0]['knowledge_bases'][0]['id'] == kb['id']
    assert member.get('/api/v1/rag/documents/' + job['document_ids'][0] + '/download').status_code == 200
    second = member.post('/api/v1/rag/documents/' + job['document_ids'][0] + '/retry').json()
    # 让嵌入模型抛出超时错误，检查工作进程如何保存失败。
    def fail_embed(*args):
        raise ModelCallError('MODEL_TIMEOUT', 'timeout')
    monkeypatch.setattr(ingestion, 'embed', fail_embed)
    asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    assert member.get('/api/v1/rag/index-jobs/' + second['job_id']).json()['status'] == 'failed'
    assert member.post('/api/v1/rag/query', json={'query': '救生艇', 'knowledge_base_ids': [kb['id']]}).json()['citations'][0]['document_version'] == 1
    assert member.delete('/api/v1/files/' + file['id']).status_code == 200
    assert member.post('/api/v1/rag/query', json={'query': '救生艇', 'knowledge_base_ids': [kb['id']]}).json()['hits'] == []
    assert member.get('/api/v1/rag/documents/' + job['document_ids'][0] + '/download').status_code == 404


# 验证租户私有及共享权限，并检查来源移除后的可见性。
def test_tenant_private_shared_permissions_and_removed_source(setup_rag):
    env, admin, member, kb, file, engine = setup_rag
    job = submit(member, kb, file)
    asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    other = env.client('two_admin')
    query = {'query': '救生艇', 'knowledge_base_ids': [kb['id']]}
    assert other.post('/api/v1/rag/query', json=query).status_code == 404
    assert admin.post('/api/v1/rag/query', json=query).status_code == 404
    body = {key: kb[key] for key in ('name', 'description', 'visibility', 'embedding_model_id', 'rerank_model_id', 'chunk_size', 'chunk_overlap')}
    body.update(visibility='organization', expected_revision=kb['revision'])
    assert member.patch('/api/v1/rag/knowledge-bases/' + kb['id'], json=body).status_code == 200
    assert admin.post('/api/v1/rag/query', json=query).json()['hits']
    assert admin.get('/api/v1/rag/documents/' + job['document_ids'][0] + '/download').status_code == 200
    assert admin.delete('/api/v1/rag/documents/' + job['document_ids'][0]).status_code == 403
    assert member.delete('/api/v1/rag/knowledge-bases/' + kb['id']).status_code == 200
    assert admin.post('/api/v1/rag/query', json=query).status_code == 404
    assert member.get('/api/v1/files').json()['items'][0]['status'] == 'ready'


# 验证租约被接管后旧进程不能提交，嵌入期间删除也能生效。
def test_lease_takeover_rejects_stale_worker_and_delete_during_embedding(setup_rag, owner_engine, monkeypatch):
    from datetime import UTC, datetime, timedelta
    env, admin, member, kb, file, engine = setup_rag
    job = submit(member, kb, file)
    old = rag_worker.claim(engine, env.accounts['one_member'].org_id)
    with Session(owner_engine) as db, db.begin():
        db.execute(update(KnowledgeJob).where(KnowledgeJob.id == old['id']).values(lease_until=datetime.now(UTC) - timedelta(seconds=1)))
    current = rag_worker.claim(engine, env.accounts['one_member'].org_id)
    assert current['attempts'] == 2 and current['lease_token'] != old['lease_token']
    with pytest.raises(ingestion.LeaseLost):
        ingestion.execute(old)
    # 在嵌入期间将原始文件标记为删除，复现发布竞争。
    def deleted(conn, texts):
        with Session(owner_engine) as db, db.begin():
            db.execute(update(FileAsset).where(FileAsset.id == UUID(file['id'])).values(status='deleted'))
        return [[1., .25, .5, .1] for _ in texts]
    monkeypatch.setattr(ingestion, 'embed', deleted)
    with pytest.raises(ModelCallError) as exc:
        ingestion.execute(current)
    assert exc.value.code == 'RAG_ACCESS_REVOKED'
    ingestion.finish_error(current, exc.value.code)
    assert member.get('/api/v1/rag/index-jobs/' + job['job_id']).json()['error_code'] == 'RAG_ACCESS_REVOKED'
    assert member.post('/api/v1/rag/query', json={'query': '救生艇', 'knowledge_base_ids': [kb['id']]}).json()['hits'] == []


# 验证模型变更后降级到关键词检索，已有引用会阻止删除模型。
def test_model_edit_degrades_to_lexical_and_references_protect_model_delete(setup_rag, monkeypatch):
    env, admin, member, kb, file, engine = setup_rag
    submit(member, kb, file); asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    assert admin.delete('/api/v1/model-configs/' + kb['embedding_model_id']).json()['error']['code'] == 'MODEL_IN_USE'
    # 模拟已配置模型发生变化，使检索进入回退路径。
    def unavailable(*args, **kwargs):
        raise ModelCallError('RAG_MODEL_CHANGED', 'model changed')
    monkeypatch.setattr(retrieval, 'embed', unavailable)
    response = member.post('/api/v1/rag/query', json={'query': '救生艇', 'knowledge_base_ids': [kb['id']]}).json()
    assert response['citations'] and response['citations'][0]['channels'] == ['bm25']
    assert response['diagnostics']['degraded'] and 'RAG_MODEL_CHANGED' in response['diagnostics']['warnings']


# 验证聊天真正收到证据，只保存实际引用，并遮蔽已撤权来源。
def test_chat_receives_evidence_saves_only_actual_citations_and_redacts_revoked_sources(setup_rag, monkeypatch):
    import json
    import httpx
    from app.services import chat_modes
    from tests.test_chat_runs import mocked, events
    from tests.test_model_stream import ByteStream
    env, admin, member, kb, file, engine = setup_rag
    submit(member, kb, file); asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    model = admin.post('/api/v1/model-configs', json={'name': '引用问答测试', 'model_type': 'chat', 'provider': 'api',
        'base_url': 'http://chat.test/v1', 'model_name': 'chat-test', 'max_tokens': 512, 'context_window_tokens': 16384}).json()
    conv = member.post('/api/v1/conversations', json={'model_config_id': model['id'], 'knowledge_base_ids': [kb['id']]}).json()['id']
    assert member.patch(f'/api/v1/conversations/{conv}/mode', json={'chat_mode': 'plan'}).status_code == 409
    bodies = []
    # 记录模型输入并返回同时含有效与越界编号的回答。
    def handler(request):
        bodies.append(json.loads(request.content))
        text = '救生艇应每月检查[1]，无效编号[99]。'
        raw = ('data: ' + json.dumps({'choices': [{'delta': {'content': text}}]}) + '\n\ndata: [DONE]\n\n').encode()
        return httpx.Response(200, stream=ByteStream([raw]))
    mocked(monkeypatch, handler)
    question = '救生艇多久检查？请详细解释'
    response = member.post(f'/api/v1/conversations/{conv}/runs', json={'client_request_id': str(uuid4()), 'content': question})
    frames = events(response)
    assert frames[-1]['type'] == 'completed', frames
    rag = frames[-1]['message']['run']['rag']
    assert rag['evidence_count'] > 0 and [item['n'] for item in rag['citations']] == [1]
    assert rag['unresolved_citation_numbers'] == [99]
    assert bodies[0]['messages'][-1]['content'] == '救生艇多久检查？' + chat_modes.freeze('ask')['knowledge_answer_suffix']
    assert any('知识库参考片段 [1]' in row['content'] and '救生艇' in row['content'] for row in bodies[0]['messages'])
    assert any(row['type'] == 'status' and row.get('rag') for row in frames)
    saved = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert [row['content'] for row in saved if row['role'] == 'user'] == [question]
    history = saved[-1]
    assert history['run']['rag']['citations'][0]['filename'] == file['name']
    assert member.delete('/api/v1/rag/knowledge-bases/' + kb['id']).status_code == 200
    history = member.get(f'/api/v1/conversations/{conv}/messages').json()['items'][-1]
    assert history['run']['rag']['citations'] == [] and history['run']['rag']['candidates'] == []
    assert member.post(f'/api/v1/conversations/{conv}/runs', json={'client_request_id': str(uuid4()), 'content': '继续'}).status_code == 404
    assert member.patch(f'/api/v1/conversations/{conv}/knowledge', json={'knowledge_base_ids': []}).status_code == 200


# 验证重排概率边界，并拒绝无效对数概率。
def test_qwen_probability_bounds_and_invalid_logprobs():
    from app.integrations.rerank_protocols import score
    exact, lower, upper = score({'logprobs': [{'token': 'yes', 'logprob': -.1, 'top_logprobs': [{'token': 'no', 'logprob': -3.}]}]})
    assert .9 < exact <= 1 and exact == lower == upper
    top = [{'token': 'yes' if index == 0 else f'other{index}', 'logprob': -.1 - index} for index in range(20)]
    approximate, lower, upper = score({'logprobs': [{'token': 'yes', 'logprob': -.1, 'top_logprobs': top}]})
    assert lower <= approximate <= upper and upper - lower < .01
    with pytest.raises(ModelCallError):
        score({'logprobs': []})


# 构造不同候选令牌解码为相同文本时的模型响应。
@pytest.fixture
def qwen_duplicate_text_response():
    # 真实菜谱测试响应：两个不同候选均解码为空格，且 top20 中没有精确的 yes。
    candidates = [
        (' no', -1.0832080841064453), (' No', -3.132936477661133),
        ('no', -3.2070789337158203), ('No', -3.7592287063598633),
        ('不', -4.765435695648193), ('_no', -4.8283514976501465),
        (' ', -5.108306884765625), (' 不', -5.131824493408203),
        ('.no', -5.365758419036865), ('无', -5.65234375),
        ('-no', -5.706116676330566), (' нет', -5.759450912475586),
        (' NO', -5.772398948669434), (' not', -5.819759845733643),
        (' n', -5.820431709289551), ('"No', -6.117774486541748),
        ('.No', -6.1442766189575195), (' ', -6.327370643615723),
        (' none', -6.367705345153809), ('NO', -6.5384931564331055),
    ]
    top = [{'token': token, 'logprob': value} for token, value in candidates]
    return {'response': ' no', 'logprobs': [{**top[0], 'top_logprobs': top}]}


# 验证重复解码文本不会使重排得分超出概率边界。
@pytest.mark.parametrize('present', ['yes', 'no'])
def test_qwen_duplicate_decoded_tokens_preserve_probability_bounds(qwen_duplicate_text_response, present):
    from app.integrations.rerank_protocols import score
    payload = qwen_duplicate_text_response
    top = payload['logprobs'][0]['top_logprobs']
    top[2]['token'] = present
    assert len(top) == 20 and len({item['token'] for item in top}) == 19
    # 只使用精确标签的概率，不将前导空格或大小写变体合并。
    bound = 1 / (1 + math.exp(top[2]['logprob'] - top[-1]['logprob']))
    approximate, lower, upper = score(payload)
    assert lower == pytest.approx(1 - bound if present == 'yes' else 0.)
    assert upper == pytest.approx(1. if present == 'yes' else bound)
    assert approximate == pytest.approx((lower + upper) / 2)


# 验证缺少目标概率时，只有完整候选列表才支持回退计算。
@pytest.mark.parametrize('count', [0, 19, 21])
def test_qwen_missing_probability_requires_full_top20(count):
    from app.integrations.rerank_protocols import score
    top = [{'token': f'other{index}', 'logprob': -1. - index} for index in range(count)]
    with pytest.raises(ModelCallError) as caught:
        score({'logprobs': [{'token': 'no', 'logprob': -.1, 'top_logprobs': top}]})
    assert caught.value.code == 'RERANK_LOGPROBS_UNAVAILABLE'


# 验证不合法的候选概率在评分前被拒绝。
@pytest.mark.parametrize('value', [math.nan, math.inf, -math.inf, .1, 'invalid', None])
def test_qwen_invalid_candidate_probability_is_rejected(qwen_duplicate_text_response, value):
    from app.integrations.rerank_protocols import score
    qwen_duplicate_text_response['logprobs'][0]['top_logprobs'][6]['logprob'] = value
    with pytest.raises(ModelCallError) as caught:
        score(qwen_duplicate_text_response)
    assert caught.value.code == 'RERANK_LOGPROBS_UNAVAILABLE'


# 验证缺少精确标签时不能据近似文本计算分数。
def test_qwen_missing_exact_labels_is_rejected(qwen_duplicate_text_response):
    from app.integrations.rerank_protocols import score
    qwen_duplicate_text_response['logprobs'][0]['top_logprobs'][2]['token'] = 'No'
    with pytest.raises(ModelCallError) as caught:
        score(qwen_duplicate_text_response)
    assert caught.value.code == 'RERANK_LOGPROBS_UNAVAILABLE'


# 验证格式损坏的概率响应不会产生有效得分。
@pytest.mark.parametrize('payload', [
    {}, {'logprobs': None}, {'logprobs': [None]},
    {'logprobs': [{'token': 'no', 'logprob': -.1, 'top_logprobs': [None]}]},
])
def test_qwen_malformed_probability_response_is_rejected(payload):
    from app.integrations.rerank_protocols import score
    with pytest.raises(ModelCallError) as caught:
        score(payload)
    assert caught.value.code == 'RERANK_LOGPROBS_UNAVAILABLE'


# 验证模型网关发送重排需要的原始概率请求。
def test_gateway_uses_qwen_raw_probability_protocol(monkeypatch, qwen_duplicate_text_response):
    import json
    import httpx
    from app.integrations import models
    monkeypatch.setattr(get_settings(), 'ollama_num_ctx', 16384)
    calls = []
    # 记录网关请求中的概率选项，并返回受控模型结果。
    def handler(request):
        body = json.loads(request.content); calls.append(body)
        assert request.url.path == '/api/generate'
        assert body['raw'] and body['logprobs'] and body['options']['num_predict'] == 1
        assert body['options']['num_ctx'] == 65536
        if '<Document>: relevant' not in body['prompt']:
            return httpx.Response(200, json=qwen_duplicate_text_response)
        return httpx.Response(200, json={'logprobs': [{'token': 'yes', 'logprob': -.1,
            'top_logprobs': [{'token': 'no', 'logprob': -2.}]}]})
    monkeypatch.setattr(models, 'make_client', lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    connection = models.ModelConnection('ollama', 'rerank', 'http://model.test', 'dengcao/Qwen3-Reranker-8B:Q4_K_M',
                                         context_window_tokens=65536)
    rows = models.rerank(connection, 'query', ['relevant', 'other'])
    assert len(calls) == 2 and rows[0]['index'] == 0 and rows[0]['relevance_score'] > rows[1]['relevance_score']
    assert rows[1]['lower'] == 0 and rows[1]['upper'] < .04

