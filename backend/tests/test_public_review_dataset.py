"""核对海洋同行评审题库的来源哈希、论文分组、逐条引文及参考答案隔离。"""
import asyncio
import hashlib
import json
from collections import Counter

import pytest
from pydantic import ValidationError

from app.integrations.models import ModelConnection
from app.modules.agents.loop_contracts import LoopAction
from app.modules.evaluations.contracts import DatasetInput
from app.modules.evaluations.grading import aggregate, grade
from app.modules.evaluations.public_review import DATA_ROOT, public_review_dataset
from app.modules.evaluations.sandbox import Sandbox


# 验证冻结来源及分组导出文件的哈希与登记值一致。
def test_frozen_sources_and_split_exports_have_valid_hashes():
    manifest = json.loads((DATA_ROOT / 'manifest.json').read_text(encoding='utf-8'))
    dataset = public_review_dataset()
    assert len(dataset.cases) == manifest['case_count'] == 18
    assert len(manifest['sources']) == manifest['paper_count'] == 6
    assert Counter(c.provenance.split for c in dataset.cases) == manifest['split_counts']
    exports = {}
    for split in manifest['split_counts']:
        export = DatasetInput.model_validate_json((DATA_ROOT / f'dataset-{split}.json').read_text(encoding='utf-8'))
        assert len(export.cases) == 6
        assert all(c.provenance.split == split for c in export.cases)
        exports[split] = {c.provenance.source_group for c in export.cases}
    assert not exports['development'] & exports['validation']
    assert not exports['development'] & exports['holdout']
    assert not exports['validation'] & exports['holdout']
    for source in manifest['sources'].values():
        payload = (DATA_ROOT / source['snapshot']).read_bytes()
        assert hashlib.sha256(payload).hexdigest() == source['snapshot_sha256']


# 验证每条标注均能追溯到所选原始来源。
@pytest.mark.parametrize('case_id', [case.id for case in public_review_dataset().cases])
def test_every_annotation_is_grounded_in_the_selected_original_sources(case_id):
    case = next(c for c in public_review_dataset().cases if c.id == case_id)
    manifest = json.loads((DATA_ROOT / 'manifest.json').read_text(encoding='utf-8'))
    mapping = next(m for m in manifest['cases'] if m['case_id'] == case_id)
    paper = json.loads((DATA_ROOT / f'{case.provenance.source_group}.json').read_text(encoding='utf-8'))
    selected_pages = [paper['manuscript']['pages'][index - 1] for index in mapping['pages']]
    assert all(page in case.material for page in selected_pages)
    assert any(mapping['manuscript_quote'] in page for page in selected_pages)
    assert mapping['manuscript_quote'] in case.reference_notes
    reviewer = next(r for r in paper['reviews'] if r['id'] == mapping['reviewer'])
    source = next(s for s in case.provenance.sources if s.role == 'review')
    if source.url == reviewer['url']:
        assert mapping['review_quote'] in reviewer['text']
        assert hashlib.sha256(reviewer['text'].encode()).hexdigest() == source.sha256
    else:
        attachment = next(a for a in reviewer['attachments'] if a['url'] == source.url)
        assert mapping['review_quote'] in ' '.join(attachment['pages'])
        assert source.sha256 == attachment['sha256']
    assert mapping['review_quote'] in case.reference_notes
    assert source.attribution == reviewer['attribution']
    assert not any(f'-AC{i}' in reviewer['text'] for i in range(1, 10))
    assert case.provenance.sources[0].sha256 == paper['manuscript']['sha256']
    assert case.provenance.annotation_status == 'curated_pending_expert_review'
    assert all(not rule.required for rule in case.assertions if rule.kind in {'contains_any', 'quote'})


# 验证标准答案与评审来源信息不会进入沙箱上下文或文件读取结果。
def test_gold_and_review_provenance_never_enter_sandbox_context_or_file_reads():
    case = public_review_dataset().cases[0].model_dump(mode='json')
    case['reference_notes'] += ' PRIVATE_GOLD_SENTINEL'
    review = next(s for s in case['provenance']['sources'] if s['role'] == 'review')
    review['attribution'] += ' PRIVATE_REVIEW_SENTINEL'
    # 提供沙箱所需的异步事件接口，此场景只核对可读内容。
    async def emit(*args):
        pass
    sandbox = Sandbox({'name': 'review', 'instructions': 'review', 'skills': []}, case,
        {'timeout_seconds': 30, 'max_rounds': 4}, ModelConnection('ollama', 'chat', 'http://model.test', 'test'), emit)
    snapshot = sandbox.snapshot(0)
    encoded = json.dumps(snapshot, default=str)
    assert 'PRIVATE_GOLD_SENTINEL' not in encoded and 'PRIVATE_REVIEW_SENTINEL' not in encoded
    assert 'reference_notes' not in encoded and 'assertions' not in encoded and 'provenance' not in encoded
    assert review['url'] not in encoded
    # 通过沙箱工具读取材料并检查可见数据的边界。
    async def read():
        await sandbox.tool(LoopAction(action='tool', summary='read', name='read_file',
            arguments={'file_id': sandbox.material_id, 'max_characters': 10000}), snapshot)
    asyncio.run(read())
    assert sandbox.files[sandbox.material_id]['content'] == case['material']
    assert 'PRIVATE_GOLD_SENTINEL' not in json.dumps(sandbox.snapshot(1), default=str)


# 验证同一论文不能通过更改标签进入两个数据分组。
def test_same_paper_cannot_be_relabelled_into_two_splits():
    draft = public_review_dataset().model_dump(mode='json')
    draft['cases'][1]['provenance']['split'] = 'holdout'
    with pytest.raises(ValidationError, match='同一论文'):
        DatasetInput.model_validate(draft)


# 验证可移植 JSONL 中的评审参考不进入模型输入。
def test_portable_jsonl_keeps_assessor_references_out_of_model_inputs():
    inputs = [json.loads(line) for line in (DATA_ROOT / 'inputs.jsonl').read_text(encoding='utf-8').splitlines()]
    references = [json.loads(line) for line in (DATA_ROOT / 'references.jsonl').read_text(encoding='utf-8').splitlines()]
    assert len(inputs) == len(references) == 18
    assert {item['id'] for item in inputs} == {item['id'] for item in references}
    for item in inputs:
        assert set(item) == {'id', 'prompt', 'material', 'clarification'}
    for item in references:
        assert 'reference_notes' in item and 'provenance' in item and 'material' not in item


# 验证随项目提供的数据集损坏时拒绝加载。
def test_corrupted_bundled_dataset_fails_closed(tmp_path, monkeypatch):
    from app.modules.evaluations import public_review
    for name in ('dataset.json', 'manifest.json'):
        (tmp_path / name).write_bytes((DATA_ROOT / name).read_bytes())
    with (tmp_path / 'dataset.json').open('ab') as file:
        file.write(b' ')
    monkeypatch.setattr(public_review, 'DATA_ROOT', tmp_path)
    with pytest.raises(ValueError, match='完整性校验失败'):
        public_review.public_review_dataset()


# 验证单凭词汇重合不能判为专业评审通过。
def test_lexical_overlap_cannot_grant_professional_pass():
    from types import SimpleNamespace
    from uuid import uuid4
    case = public_review_dataset().cases[0].model_dump(mode='json')
    events = [dict(sequence=1, type='tool_result', data=dict(name='read_file', status='completed',
        material_read=True, result=dict(offset=0, content=case['material'])))]
    # 即使读过材料并复述所有关键词，结论是否合格仍需人工判断。
    output = ' '.join(value for a in case['assertions'] for value in a['values'])
    trial = SimpleNamespace(id=uuid4(), case_id=case['id'], trial_index=1, status='completed',
        outcome='pending_review', grades=grade(case, output, events), usage={}, started_at=None, finished_at=None)
    metrics, verdict = aggregate([trial], 1, {})
    assert metrics['auto_passed'] == 1 and verdict == 'pending_review'
    assert metrics['passed'] == 0 and metrics['success_rate'] is None


# 验证公开起始数据集的访问权限和版本化发布。
def test_public_starter_permissions_and_versioned_publication(environment):
    admin = environment.client('one_admin')
    response = admin.get('/api/v1/evaluations/starter', params={'source': 'marine-public'})
    assert response.status_code == 200
    draft = response.json()
    assert len(draft['cases']) == 18
    assert len(admin.get('/api/v1/evaluations/starter').json()['cases']) == 6
    assert admin.get('/api/v1/evaluations/starter', params={'source': 'unknown'}).status_code == 422
    assert environment.client('one_member').get('/api/v1/evaluations/starter', params={'source': 'marine-public'}).status_code == 403
    draft['cases'] = [c for c in draft['cases'] if c['provenance']['split'] == 'validation']
    first = admin.post('/api/v1/evaluations/datasets', json=draft)
    assert first.status_code == 201, first.text
    assert first.json()['case_count'] == 6
    assert first.json()['cases'][0]['provenance']['split'] == 'validation'
    draft['series_id'] = first.json()['series_id']
    draft['cases'][0]['reference_notes'] += '\n专家复核修订'
    second = admin.post('/api/v1/evaluations/datasets', json=draft)
    assert second.status_code == 201 and second.json()['version'] == 2
    original = admin.get('/api/v1/evaluations/datasets/' + first.json()['id']).json()
    assert not original['cases'][0]['reference_notes'].endswith('专家复核修订')
    assert original['manifest_hash'] != second.json()['manifest_hash']
