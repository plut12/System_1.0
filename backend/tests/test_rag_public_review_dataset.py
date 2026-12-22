"""验证 RAG 评审题库的来源版本、引文、数据划分及模型输入与参考答案的隔离。"""
import asyncio
import hashlib
import json
from collections import Counter

import pytest
from pydantic import ValidationError

from app.integrations.models import ModelConnection
from app.modules.agents.loop_contracts import LoopAction
from app.modules.evaluations.contracts import DatasetInput
from app.modules.evaluations.public_review import RAG_DATA_ROOT, public_review_dataset
from app.modules.evaluations.sandbox import Sandbox


# 从冻结的检索数据包读取指定 JSON 文件。
def read_json(name):
    return json.loads((RAG_DATA_ROOT / name).read_text(encoding='utf-8'))


# 验证冻结导出的哈希，并按完整论文隔离数据分组。
def test_rag_frozen_exports_hashes_and_whole_paper_splits():
    dataset, manifest = public_review_dataset('rag-public'), read_json('manifest.json')
    assert len(dataset.cases) == manifest['case_count'] == 18
    assert len(manifest['sources']) == manifest['paper_count'] == 6
    assert Counter(c.provenance.split for c in dataset.cases) == manifest['split_counts']
    assert manifest['source_access'] == 'public_mirror_not_live_verified'
    assert manifest['review_fields_used'] == ['review_text']
    groups = []
    for split in manifest['split_counts']:
        subset = DatasetInput.model_validate(read_json(f'dataset-{split}.json'))
        assert len(subset.cases) == 6
        assert all(c.provenance.split == split for c in subset.cases)
        groups.append({c.provenance.source_group for c in subset.cases})
    assert sum(map(len, groups)) == len(set.union(*groups)) == 6
    for name, expected in manifest['export_sha256'].items():
        assert hashlib.sha256((RAG_DATA_ROOT / name).read_bytes()).hexdigest() == expected
    for group, source in manifest['sources'].items():
        assert hashlib.sha256((RAG_DATA_ROOT / source['snapshot']).read_bytes()).hexdigest() == source['snapshot_sha256']
        paper = read_json(f'{group}.json')
        assert paper['manuscript']['version'].endswith('v1')
        assert 'unverified' in paper['version_note']
        # 镜像生成的 AI 评分和理由不得作为原始同行评议正文。
        for review in paper['reviews']:
            assert set(review) == {'paper_id', 'review_id', 'reviewer_id', 'review_text', 'mirror_line',
                'retrieved_at', 'text_sha256', 'url', 'mirror_url', 'id_scope', 'attribution'}
    draft = dataset.model_dump(mode='json')
    draft['cases'][1]['provenance']['split'] = 'holdout'
    with pytest.raises(ValidationError, match='同一论文'):
        DatasetInput.model_validate(draft)


# 验证检索标注逐字对应引文，且如实记录来源范围。
@pytest.mark.parametrize('case', public_review_dataset('rag-public').cases, ids=lambda c: c.id)
def test_rag_annotation_exact_quotes_and_honest_source_scope(case):
    manifest = read_json('manifest.json')
    mapping = next(m for m in manifest['cases'] if m['case_id'] == case.id)
    paper = read_json(f'{case.provenance.source_group}.json')
    review = next(r for r in paper['reviews'] if r['review_id'] == mapping['review_id'])
    assert all(paper['manuscript']['pages'][p-1] in case.material for p in mapping['pages'])
    assert mapping['manuscript_quote'] in case.material
    assert mapping['manuscript_quote'] in case.reference_notes
    assert mapping['review_quote'] in review['review_text']
    assert mapping['review_quote'] in case.reference_notes
    source = next(s for s in case.provenance.sources if s.role == 'review')
    assert hashlib.sha256(review['review_text'].encode()).hexdigest() == source.sha256
    assert review['mirror_url'] == source.url and paper['mirror']['commit'] in source.url
    assert f'line {review["mirror_line"]}' in source.locator
    assert 'not live verified' in source.locator and 'noteId=' not in source.url
    assert case.provenance.sources[0].sha256 == paper['manuscript']['sha256']
    assert case.provenance.material_kind == 'versioned_arxiv_excerpt'
    assert '未确认与会议被审稿版本一致' in case.material
    assert all(not a.required for a in case.assertions if a.kind in {'quote', 'contains_any'})
    assert case.provenance.annotation_status == 'curated_pending_expert_review'


# 验证模型输入和沙箱均排除评测参考元数据。
def test_rag_model_input_and_sandbox_exclude_reference_metadata():
    inputs = [json.loads(line) for line in (RAG_DATA_ROOT / 'inputs.jsonl').read_text(encoding='utf-8').splitlines()]
    references = [json.loads(line) for line in (RAG_DATA_ROOT / 'references.jsonl').read_text(encoding='utf-8').splitlines()]
    assert len(inputs) == len(references) == 18
    assert {i['id'] for i in inputs} == {i['id'] for i in references}
    assert all(set(i) == {'id', 'prompt', 'material', 'clarification'} for i in inputs)
    assert all('material' not in r and 'reference_notes' in r for r in references)
    case = public_review_dataset('rag-public').cases[0].model_dump(mode='json')
    case['title'] = 'PRIVATE_TITLE_SENTINEL'
    case['reference_notes'] += 'PRIVATE_GOLD_SENTINEL'
    case['provenance']['sources'][1]['attribution'] += 'PRIVATE_REVIEW_SENTINEL'
    # 提供异步事件接口，使测试集中核对沙箱可见内容。
    async def emit(*args):
        pass
    sandbox = Sandbox({'name': 'review', 'instructions': 'review', 'skills': []}, case,
        {'timeout_seconds': 30, 'max_rounds': 4}, ModelConnection('ollama', 'chat', 'http://model.test', 'test'), emit)
    # 通过沙箱的读取工具检查材料，不直接访问底层夹具。
    async def read():
        await sandbox.tool(LoopAction(action='tool', summary='read', name='read_file',
            arguments={'file_id': sandbox.material_id, 'max_characters': 10000}), sandbox.snapshot(0))
    asyncio.run(read())
    encoded = json.dumps(sandbox.snapshot(1), default=str)
    for secret in ('PRIVATE_TITLE_SENTINEL', 'PRIVATE_GOLD_SENTINEL', 'PRIVATE_REVIEW_SENTINEL', 'reference_notes', 'assertions', 'provenance'):
        assert secret not in encoded
    assert sandbox.files[sandbox.material_id]['content'] == case['material']


# 验证检索数据集损坏时拒绝加载。
def test_rag_dataset_corruption_fails_closed(tmp_path, monkeypatch):
    from app.modules.evaluations import public_review
    for name in ('dataset.json', 'manifest.json'):
        (tmp_path / name).write_bytes((RAG_DATA_ROOT / name).read_bytes())
    with (tmp_path / 'dataset.json').open('ab') as file:
        file.write(b' ')
    monkeypatch.setattr(public_review, 'RAG_DATA_ROOT', tmp_path)
    with pytest.raises(ValueError, match='完整性校验失败'):
        public_review_dataset('rag-public')


# 验证引文与第二份冻结数据包中的原文一致。
def test_rag_quotes_crosscheck_against_second_frozen_package():
    manifest, report = read_json('manifest.json'), read_json('independent-review-crosscheck.json')
    assert hashlib.sha256((RAG_DATA_ROOT / manifest['crosscheck']['snapshot']).read_bytes()).hexdigest() == manifest['crosscheck']['sha256']
    assert report['matched_case_count'] == manifest['crosscheck']['matched_cases'] == 18
    assert {c['case_id']: c['quote'] for c in report['cases']} == {c['case_id']: c['review_quote'] for c in manifest['cases']}
    for case in report['cases']:
        assert case['matches']
        for match in case['matches']:
            assert match['field'] in {'summary', 'strengths', 'weaknesses', 'questions'}
            assert ' '.join(case['quote'].split()) in ' '.join(match['text'].split())
            assert hashlib.sha256(match['text'].encode()).hexdigest() == match['text_sha256']


# 验证检索起始数据集的访问控制与发布版本不可变性。
def test_rag_starter_access_and_immutable_publication(environment):
    admin = environment.client('one_admin')
    response = admin.get('/api/v1/evaluations/starter', params={'source': 'rag-public'})
    assert response.status_code == 200
    draft = response.json()
    assert len(draft['cases']) == 18 and 'RAG' in draft['name']
    assert environment.client('one_member').get('/api/v1/evaluations/starter', params={'source': 'rag-public'}).status_code == 403
    draft['cases'] = [c for c in draft['cases'] if c['provenance']['split'] == 'validation']
    first = admin.post('/api/v1/evaluations/datasets', json=draft)
    assert first.status_code == 201, first.text
    assert first.json()['case_count'] == 6
    draft['series_id'] = first.json()['series_id']
    draft['cases'][0]['reference_notes'] += '\n专家复核修订'
    second = admin.post('/api/v1/evaluations/datasets', json=draft)
    assert second.status_code == 201 and second.json()['version'] == 2
    assert first.json()['manifest_hash'] != second.json()['manifest_hash']
    original = admin.get('/api/v1/evaluations/datasets/' + first.json()['id']).json()
    assert not original['cases'][0]['reference_notes'].endswith('专家复核修订')


# 验证真实检索协调器隔离标准答案，并要求完成材料阅读。
@pytest.mark.parametrize('case_index,fully_read', [(6, True), (1, False)])
def test_real_rag_coordinator_keeps_gold_private_and_requires_full_read(
        environment, owner_engine, monkeypatch, case_index, fully_read):
    from tests.test_evaluations import setup, create, transport, work
    admin, agent, model, _ = setup(environment)
    draft = public_review_dataset('rag-public').model_dump(mode='json')
    draft['cases'] = [draft['cases'][case_index]]
    draft['cases'][0]['reference_notes'] += ' GOLD_NEVER_IN_MODEL_CONTEXT'
    response = admin.post('/api/v1/evaluations/datasets', json=draft)
    assert response.status_code == 201, response.text
    run, _ = create(admin, agent, model, response.json())
    calls = transport(monkeypatch)
    work(environment, owner_engine)
    result = admin.get('/api/v1/evaluations/runs/' + run['id']).json()
    assert result['status'] == 'completed'
    assert result['verdict'] == ('pending_review' if fully_read else 'fail')
    assert result['metrics']['passed'] == 0
    trial = admin.get('/api/v1/evaluations/trials/' + result['trials'][0]['id']).json()
    assert next(g for g in trial['grades'] if g['kind'] == 'material_read')['passed'] is fully_read
    assert calls and all('GOLD_NEVER_IN_MODEL_CONTEXT' not in json.dumps(c) for c in calls)
