"""内置 WorkBuddy 单专家。仅模拟模型 HTTP 输出，包发布、附件、工具及下载均使用隔离夹具。"""
import hashlib
import io
import json
from uuid import uuid4
from zipfile import ZipFile

import pytest

from app.modules.agents.bundled_experts import ENTRIES
from tests.test_autonomous_tasks import get, isolated_worker, reply, respond, work
from tests.test_chat_runs import configured, mocked
from tests.test_expert_releases import ok
from tests.test_research_expert_workflows import download
from tests.test_workbuddy_attachments import upload

pytestmark = pytest.mark.current_experts

# 仅用于验证各角色读取本轮材料和保存有据可查的交付件，不能作为模型作答质量评分。
SAMPLES = {
    'R01': ('指南第1条限期12个月，方案甲需连续采集24个月。', '方案甲的采集周期已超过指南期限。'),
    'R02': ('甲摘要报告80人的准确率，乙全文报告200人的召回率。', '样本与指标均不同，不直接排名。'),
    'R03': ('申请稿列甲乙两项，生效批复仅列甲。', '乙仅作申报设想，未见批准依据。'),
    'R07': ('统计表 V1 第2行 A至C列依次为总数100、缺测10、合格72，按有效样本计。', '按有效样本复算。'),
    'R08': ('6月30日截止，A重复登记两次，B于7月1日完成。', 'A只计一次，B列入期后。'),
    'R09': ('表3样本均值从4.1增至4.4，未进行显著性检验。', '只能描述样本均值变化。'),
    'R11': ('附件甲确认版缺签章，旧稿已签。', '确认版仍需补签，不能借用旧稿签章。'),
    'S01': ('地方志甲本第6页称青溪书院，乙本第3页称清溪书院。', '两版异文并列，名称对应关系待核。'),
    'S02': ('甲乙丙三篇书评均转引同一部回忆录。', '三条转引共享一个原始出处。'),
    'S03': ('公开校史甲版第八条移至乙版第十条，文字未变。', '仅调整编号，保留新旧位置。'),
    'S04': ('扫描仪手册第2表分别列单面页数与双面图像数。', '单位和条件不同，不直接排序。'),
}
RATE = dict(total=100, missing=10, qualified=72, denominator='valid', source='统计表 V1 第2行 A至C列')
TOOLS = {'read_file', 'record_material_note', 'save_markdown', 'export_document', 'load_skill', 'read_package_resource'}


def provider(code, decisions, reviews):
    quote, finding = SAMPLES[code]

    def handler(request):
        messages = json.loads(request.content)['messages']
        instruction = messages[0]['content']
        ctx = json.loads(messages[1]['content'])
        if '独立交付检查员' in instruction:
            reviews.append(ctx)
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        decisions.append((instruction, ctx))

        def tool(key, **args):
            if any(t['name'] == key for t in ctx['discoverable_tools']):
                return reply({'action': 'focus_tools', 'summary': '查看参数', 'arguments': {'tools': [key]}})
            return reply({'action': 'tool', 'name': key, 'summary': '核对材料与交付', 'arguments': args})

        if not ctx['material_notes']:
            read = next(o for o in ctx['observations'] if o.get('name') == 'read_file')
            assert quote in json.loads(read['result'])['content']
            return tool('record_material_note', source_action_id=read['id'], quote=quote, finding=finding)
        if not ctx['loaded_skill_methods']:
            skill, = ctx['available_skills']
            return tool('load_skill', skill_key=skill['key'])
        draft = ctx['working_draft']
        if not draft:
            observations = {o['name']: json.loads(o['result']) for o in ctx['observations']
                            if o.get('name') in {'read_package_resource', 'research_rate'}}
            if 'read_package_resource' not in observations:
                path, = [p for p in ctx['package']['resource_paths'] if p.endswith('/templates/output.md')]
                return tool('read_package_resource', path=path)
            note, = ctx['material_notes']
            body = f"# {code} 核对记录\n\n《{note['title']}》“{note['quote']}”\n\n{note['finding']}"
            if code == 'R07':
                if 'research_rate' not in observations:
                    return tool('research_rate', **RATE)
                # 结果必须经协调器回到模型，不能直接从数据库或预期答案拼进交付件。
                rate = observations['research_rate']
                body += f"\n\n{rate['source']}　{rate['formula']}"
            return tool('save_markdown', name=f'{code}-核对记录.md', content=body)
        if code == 'R09' and len(ctx['artifacts']) == 1:
            return tool('export_document', file_id=draft['file']['id'], format='docx')
        task, = ctx['tasks']
        if task['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '核对记录已保存', 'changes': [
                {'task_id': task['id'], 'status': 'completed', 'evidence_action_ids': [draft['action_id']]}]})
        return reply({'action': 'reflect', 'summary': '检查文件', 'arguments': {'candidate_file_id': draft['file']['id']}})

    return handler


@pytest.mark.parametrize('key', [pytest.param(k, id=v.code) for k, v in ENTRIES.items()
                                 if v.group in {'research', 'special'}])
def test_bundled_expert_file_delivery(environment, owner_engine, monkeypatch, key):
    entry = ENTRIES[key]
    code = entry.code
    quote, finding = SAMPLES[code]
    admin, member, model, _ = configured(environment, 'api')
    path = f'/api/v1/admin/expert-bundles/{entry.group}'
    plan = ok(admin.get(path + '/preview'))
    assert plan['can_publish']
    item, = [x for x in plan['items'] if x['key'] == key]
    assert item['action'] == 'create' and not item['plugin']['blockers']
    result = ok(admin.post(path + '/publish', json={'expected_digest': plan['digest']}))
    assert result['published'] == (7 if entry.group == 'research' else 4)
    card = ok(member.get('/api/v1/agents/catalog/' + key))
    assert card['source_kind'] == 'package' and card['expert_type'] == 'agent'
    assert card['research_guide']['code'] == code
    pinned = {'expected_expert_release_id': card['release_id']}
    conv = ok(member.post('/api/v1/conversations', json={**pinned, 'agent_key': key,
        'model_config_id': model['id'], 'client_request_id': str(uuid4())}), 201)
    raw = quote.encode()
    file_id = upload(member, f'{code}-原件.txt', raw)['id']
    decisions, reviews = [], []
    isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, provider(code, decisions, reviews))
    goal = entry.tasks[1 if code == 'R07' else 0][1] + '另存 Markdown 核对记录。'
    if code == 'R09':
        goal += '从同一版主稿导出 Word。'
    run = ok(member.post(f'/api/v1/conversations/{conv["id"]}/task-runs', json={**pinned,
        'content': goal, 'attachment_ids': [file_id], 'client_request_id': str(uuid4())}), 201)
    for _ in range(3):
        work(owner_engine)
        run = get(member, run['id'])
        if run['status'] != 'waiting_tool':
            break
        assert run['state']['pending']['name'] in {'save_markdown', 'export_document'}
        respond(member, run, 'allow_once')
    assert run['status'] == 'completed', (code, run['last_error_code'])
    assert run['expert']['release_id'] == card['release_id'] and run['state']['reviewed']
    system, first = decisions[0]
    review, = reviews
    tools = {t['name'] for t in first['available_tools'] + first['discoverable_tools']}
    assert tools == TOOLS | ({'research_rate'} if code == 'R07' else set())
    assert first['package']['name'] == key and first['package']['sha256'] == item['plugin']['sha256']
    method, = decisions[-1][1]['loaded_skill_methods']
    assert method['instructions'] and method['instructions'] in system
    for ctx in (first, review, run['state']):
        coverage, = ctx['research_coverage']['files']
        assert coverage['file_id'] == file_id and coverage['status'] == 'complete'
    actions = {a['name']: a['result'] for a in run['actions'] if a['kind'] == 'tool' and a['status'] == 'completed'}
    assert actions['load_skill']['loaded']
    resource = actions['read_package_resource']
    skill, = item['plugin']['skills']
    assert resource['path'] == f'skills/{skill}/templates/output.md'
    assert resource['package_sha256'] == first['package']['sha256'] and resource['content']
    note, = [s for s in review['sources'] if s['interpretation']]
    assert note['file_id'] == file_id and note['excerpt'] == quote and note['finding'] == finding
    md = review['file']
    body = download(member, md['id'])
    assert hashlib.sha256(body).hexdigest() == md['sha256']
    assert quote in body.decode() and finding in body.decode()
    assert download(member, file_id) == raw
    final_ids = [md['id']]
    if code == 'R07':
        rate = actions['research_rate']
        assert rate['valid'] == rate['denominator_count'] == 90 and rate['percent'] == '80.00'
        assert '72/90' in body.decode() and '80.00%' in body.decode() and RATE['source'] in body.decode()
    if code == 'R09':
        export, = review['published_exports']
        assert export['format'] == 'docx' and export['source_sha256'] == md['sha256']
        with ZipFile(io.BytesIO(download(member, export['file_id']))) as archive:
            assert finding in archive.read('word/document.xml').decode()
        final_ids.append(export['file_id'])
    assert run['state']['final_file_ids'] == final_ids
