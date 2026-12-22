"""验证规划器生成的写作动作包含可执行的来源引用，并能处理缺少来源记录的情况。"""
import asyncio
import copy
import json
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.integrations.models import ModelConnection
from app.modules.agents import loop_model
from app.modules.agents.decision_schema import DecisionSchema
from app.modules.agents.harness import schema_messages, structured_generate
from app.modules.agents.loop_memory import durable_context
from app.modules.agents.loop_tools import TOOL_DESCRIPTIONS, WriteDocumentSection
from app.modules.agents.planning_runtime import upgrade_state, writing_source_action_ids
from app.services.context_builder import estimate, input_budget


# 构造指定编号、终态及结果的工具动作。
def action(number, name, result, *, status='completed'):
    return SimpleNamespace(id=UUID(int=number), name=name, kind='tool', status=status,
                           result=result, arguments={})


# 以混合类型的动作构造来源登记快照，供写作校验使用。
def snapshot(provider='ollama'):
    rows = [
        action(1, 'web_search', {'source': 'crossref', 'items': [
            {'url': 'https://doi.org/10.1234/example', 'title': 'A real source', 'summary': 'Evidence'}]}),
        action(2, 'read_file', {'file_id': str(UUID(int=20)), 'sha256': 'abc', 'content': 'Source text',
                              'offset': 0, 'total_characters': 11}),
        action(3, 'record_material_note', {'material_note': {
            'file_id': str(UUID(int=20)), 'sha256': 'abc', 'quote': 'Source',
            'offset': 0, 'end_offset': 6, 'title': 'Material note'}}),
        action(4, 'write_document_section', {'file': {'id': str(UUID(int=40)), 'name': 'draft.md'}}),
        action(5, 'assemble_document', {'file': {'id': str(UUID(int=50)), 'name': 'combined.md'}}),
        action(6, 'web_search', {'items': [{'url': 'https://example.org/failed', 'title': 'Failed'}]}, status='failed'),
        action(7, 'read_file', {'file_id': str(UUID(int=20)), 'sha256': 'abc', 'content': 'Failed', 'offset': 0},
               status='failed'),
        action(8, 'record_material_note', {'material_note': {'quote': 'Failed'}}, status='failed'),
    ]
    return {
        'state': upgrade_state({'tasks': [{'id': 'write', 'title': 'Write a report',
            'acceptance': 'Use real evidence', 'status': 'running'}], 'plan_version': 1, 'approved_version': 1,
            'observations': [{'id': str(rows[3].id), 'name': 'write_document_section', 'kind': 'tool',
                              'result': rows[3].result}], 'artifacts': [], 'reviewed': False}),
        'request': {'content': 'Write using the evidence already collected', 'history': []},
        'connection': ModelConnection(provider, 'chat', 'http://unused.invalid', 'model', .2, 4096, ''),
        'window': 32768, 'rounds': 6, 'round_limit': 32,
        'tools': [{'name': 'write_document_section', 'description': TOOL_DESCRIPTIONS['write_document_section'],
                   'parameters': WriteDocumentSection.model_json_schema()}],
        'agents': [], 'skills': [], **durable_context(rows),
    }


# 构造写作决策，并按需携带候选来源动作标识。
def write_decision(ids=None):
    arguments = {'title': 'Report', 'instructions': 'Write with real sources', 'target_characters': 800}
    if ids is not None:
        arguments['source_action_ids'] = ids
    return {'action': 'tool', 'name': 'write_document_section', 'summary': 'Write the report',
            'task_id': 'write', 'arguments': arguments}


# 验证写作语法与目录在预算内仍要求使用真实来源。
@pytest.mark.parametrize('provider', ['ollama', 'api'])
def test_writing_grammar_and_catalog_retain_real_source_contract_within_budget(provider):
    value = snapshot(provider)
    before = copy.deepcopy(value)
    messages, schema = loop_model.prepare_decision(value)
    dto = schema.model_json_schema()['$defs']['Arguments_write_document_section']
    references = dto['properties']['source_action_ids']
    assert set(references['items']['enum']) == {str(UUID(int=i)) for i in (1, 2, 3)}
    assert 'source_action_ids' not in dto['required']
    catalog = json.loads(messages[1]['content'])['available_tools'][0]
    assert all(name in catalog['description'] for name in ('web_search', 'read_file', 'record_material_note'))
    assert '生成稿' in catalog['description'] and '省略' in catalog['description']
    _, budget = input_budget(provider, value['window'], value['_decision_connection'].max_tokens)
    assert estimate(schema_messages(messages, schema)) <= budget - 1024
    assert value['state'] == before['state'] and value['tools'] == before['tools']


# 验证来源登记缺失或为空时继续自动选择证据。
@pytest.mark.parametrize('ids', [None, []])
def test_empty_or_missing_source_ledger_preserves_automatic_evidence_selection(ids):
    value = snapshot()
    for key in ('evidence', 'material_sources', 'material_notes'):
        value.pop(key, None)
    schema = DecisionSchema(value)
    assert 'write_document_section' in schema.allowed_tool_names
    reference = schema.model_json_schema()['$defs']['Arguments_write_document_section']['properties']['source_action_ids']
    assert reference['maxItems'] == 0 and reference['items'].get('enum') != []
    assert schema.model_validate(write_decision(ids)).name == 'write_document_section'


# 验证模型不得把生成结果、失败或未知动作声明为有效来源。
@pytest.mark.parametrize('number', [4, 5, 6, 7, 8, 999])
def test_model_validation_rejects_generated_failed_or_unknown_source_actions(number):
    schema = DecisionSchema(snapshot())
    with pytest.raises(ValidationError) as caught:
        schema.model_validate(write_decision([str(UUID(int=number))]))
    issue = caught.value.errors(include_input=False, include_context=False)[0]
    assert issue['loc'] == ('arguments', 'source_action_ids')
    assert issue['type'] == 'source_action_ids_require_successful_evidence'
    assert schema.model_validate(write_decision([str(UUID(int=1)), str(UUID(int=3))])).name == 'write_document_section'


# 验证来源无效时先在模型校验阶段修正，再允许执行动作。
def test_invalid_source_is_corrected_inside_harness_before_an_action_can_be_executed():
    value = snapshot('api')
    messages, schema = loop_model.prepare_decision(value)
    requests = []

    # 记录模型输入，先返回无效来源标识，再提供有效标识。
    async def stream(connection, sent, **kwargs):
        requests.append(sent)
        ids = [str(UUID(int=4))] if len(requests) == 1 else [str(UUID(int=1))]
        yield {'type': 'delta', 'text': json.dumps(write_decision(ids))}
        yield {'type': 'result', 'finish_reason': 'stop', 'diagnostics': {}, 'first_content_ms': 0}

    parsed, metadata = asyncio.run(structured_generate(
        connection=value['_decision_connection'], window=value['window'], messages=messages,
        schema=schema, decode=loop_model.decode, normalize=lambda item: (item, []), stream=stream))
    assert len(requests) == 2 and metadata['repairs'] == 1
    assert parsed.arguments['source_action_ids'] == [str(UUID(int=1))]
    repair = json.loads(requests[1][-1]['content'])
    assert repair['validation_errors'] == [{'path': 'arguments.source_action_ids',
        'code': 'source_action_ids_require_successful_evidence'}]


# 验证上下文预算不足时不会静默丢弃来源约束。
def test_low_context_budget_does_not_silently_drop_the_source_contract():
    value = snapshot('api')
    value['window'] = 16384
    value['connection'] = replace(value['connection'], max_tokens=1536)
    value['request']['history'] = [{'role': 'user', 'content': 'Old optional history ' * 1000}]
    messages, schema = loop_model.prepare_decision(value)
    payload = json.loads(messages[1]['content'])
    assert value['context_metrics']['compacted']
    assert payload['request']['content'] == value['request']['content']
    assert 'record_material_note' in payload['available_tools'][0]['description']
    assert set(schema.model_json_schema()['$defs']['Arguments_write_document_section']['properties']
               ['source_action_ids']['items']['enum']) == {str(UUID(int=i)) for i in (1, 2, 3)}
    assert payload['evidence_actions'] == [str(UUID(int=i)) for i in (1, 2, 3)]
    _, budget = input_budget('api', value['window'], value['_decision_connection'].max_tokens)
    assert estimate(schema_messages(messages, schema)) <= budget - 1024


# 验证来源投影去重登记标识并忽略旧数据中的无效标识。
def test_source_projection_deduplicates_ledger_ids_and_ignores_legacy_invalid_ids():
    value = snapshot()
    value['evidence'].extend([copy.deepcopy(value['evidence'][0]), {'action_id': 'legacy-non-uuid'}])
    value['material_sources'].append({'action_id': str(UUID(int=1))})
    assert writing_source_action_ids(value) == [str(UUID(int=i)) for i in (1, 2, 3)]


# 验证旧工具或定制工具没有来源字段时保留原有契约。
def test_old_or_custom_tool_schema_without_source_field_keeps_its_contract():
    value = snapshot()
    value['tools'][0]['parameters'] = {'type': 'object', 'properties': {'title': {'type': 'string'}},
                                       'required': ['title']}
    value['tools'].append({'name': 'list_files', 'parameters': {'type': 'object', 'properties': {}}})
    value['state']['observations'] = []
    value.pop('evidence')
    value.pop('material_sources')
    schema = DecisionSchema(value)
    assert schema.allowed_tool_names == {'write_document_section', 'list_files'}
    assert schema.model_json_schema()['$defs']['Arguments_write_document_section'] == value['tools'][0]['parameters']
    assert schema.model_validate({'action': 'tool', 'name': 'write_document_section',
                                  'summary': 'Write', 'arguments': {'title': 'Report'}}).name == 'write_document_section'


# 验证规划发现阶段即使尚不能执行工具也保留来源约束。
def test_planning_discovery_retains_the_source_contract_before_tools_are_executable():
    value = snapshot()
    value['state']['approved_version'] = None
    messages, schema = loop_model.prepare_decision(value)
    payload = json.loads(messages[1]['content'])
    assert schema.allowed_tool_names == set() and payload['available_tools'] == []
    assert 'record_material_note' in payload['discoverable_tools'][0]['description']
    assert '生成稿' in payload['discoverable_tools'][0]['description']


# 验证大量来源动作下生成索引仍适合一万六千词元预算。
@pytest.mark.parametrize('provider', ['ollama', 'api'])
@pytest.mark.parametrize('source_count', [56, 64, 96])
def test_many_source_actions_keep_a_bounded_generation_index_within_16k_budget(provider, source_count):
    value = snapshot(provider)
    value['window'] = 16384
    value['connection'] = replace(value['connection'], max_tokens=1536)
    material = value['material_sources'][0]
    value['material_sources'] = [{**material, 'action_id': str(UUID(int=100 + index))}
                                 for index in range(source_count)]
    before = copy.deepcopy(value['material_sources'])
    messages, schema = loop_model.prepare_decision(value)
    payload = json.loads(messages[1]['content'])
    references = schema.model_json_schema()['$defs']['Arguments_write_document_section']['properties']['source_action_ids']
    assert references['items']['enum'] == payload['evidence_actions']
    assert len(payload['evidence_actions']) == 24
    assert value['material_sources'] == before
    assert schema.model_validate(write_decision([])).name == 'write_document_section'
    # 若服务忽略输出语法却返回了真实的旧来源，执行器仍应接受它；
    # 限长语法之外的完整来源清单继续有效。
    assert str(UUID(int=100)) not in payload['evidence_actions']
    assert schema.model_validate(write_decision([str(UUID(int=100))])).name == 'write_document_section'
    _, budget = input_budget(provider, value['window'], value['_decision_connection'].max_tokens)
    assert estimate(schema_messages(messages, schema)) <= budget - 1024
