"""V1.1 虚构项目 ML-2027-01。仅模拟模型的 HTTP 响应，组织、文件和任务均由测试夹具隔离。"""
import hashlib
import io
import json
from dataclasses import dataclass, replace
from uuid import uuid4
from zipfile import ZipFile

import pytest

from tests.test_autonomous_tasks import get, isolated_worker, reply, respond, work
from tests.test_chat_runs import configured, mocked
from tests.test_expert_releases import ok
from tests.test_workbuddy_attachments import upload

pytestmark = pytest.mark.current_experts


@dataclass(frozen=True)
class Case:
    code: str
    key: str
    skill: str
    goal: str
    materials: tuple[tuple[str, str], ...]
    quote: str
    finding: str


# 保留示例中的条款编号、标点和数字。测试容器无需挂载 docs 目录。
MEASUREMENT = ('E01-核算确认单.txt', '第2行　D-01 V1 的 I-01 实测为 980 条有效记录，按整数计。'
                                  '此结果只证明有效数量，未核定短缺原因，也不代表项目验收结论。')
CHECKLIST = 'references/evidence-checklist.md'
CASES = (
    Case('R04', 'project-mandate', 'mandate-map', '提取批复第二条，写任务书指标节并导出 DOCX',
         (('P01-任务批复.txt', '第二条　仅批准提交一套馆藏目录数据集。有效记录不少于1,000条，'
                             '按本项目 K04《目录质量口径》V1 逐条复核。暂不设立独立检索平台建设任务。'),),
         '有效记录不少于1,000条', 'P01 第二条只批准一套数据集。I-01 按 K04 V1 逐条复核，平台建设不纳入任务。'),
    Case('R05', 'project-opening', 'validation-plan', '写开题报告中 I-01 的验证方案',
         (('B01-任务书V1确认摘录.txt', '§2　I-01 有效记录数不少于 1,000 条，按 K04 V1 全量逐条核验。'),),
         '按 K04 V1 全量逐条核验', 'B01 §2 要求逐条核验，拟保留逐条复核表并汇总有效记录数。'),
    Case('R06', 'project-docs', 'meeting-minutes', '整理会议纪要，区分延期建议与决定',
         (('M01-会议原始记录.txt', '议题一　质量组报告部分编号存在版本冲突，建议把交付期限延至 2027 年 7 月 31 日。'
                               '会议未批准延期，需另查正式变更手续。'),),
         '会议未批准延期', 'M01 议题一的 7 月 31 日是建议日期，正式变更手续待核。'),
    Case('R10', 'project-summary', 'result-reconcile', '按核算单写总结中的实际结果及限制',
         (MEASUREMENT,), '实测为 980 条有效记录', 'E01 第2行证明实测数量，短缺原因与验收结论尚待核实。'),
    Case('R12', 'project-evidence-audit', 'claim-audit', '用核算单审校总结第一段，单独保存问题单',
         (('S01-待审总结节选.txt', '第1段　按计划表 P05，已完成 1,005 条有效记录，达到 I-01 要求。'), MEASUREMENT),
         '实测为 980 条有效记录', 'S01 第1段将计划数 1,005 写成实绩，与 E01 第2行冲突。建议改为 980 条并撤回达标结论。'),
)


def model_for(case, decisions, reviews, prepare_note=None):
    """从 Worker 返回的真实观察中选择动作，允许纠错用例单独构造笔记参数。"""
    def provider(request):
        messages = json.loads(request.content)['messages']
        context = json.loads(messages[1]['content'])
        if '独立交付检查员' in messages[0]['content']:
            reviews.append(context)
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        decisions.append(context)
        for method in context['loaded_skill_methods']:
            if method.get('preloaded'):
                assert method['name'] in messages[0]['content']

        def tool(tool_name, **arguments):
            if any(item['name'] == tool_name for item in context['discoverable_tools']):
                return reply({'action': 'focus_tools', 'summary': '查看所需工具的参数',
                              'arguments': {'tools': [tool_name]}})
            return reply({'action': 'tool', 'name': tool_name, 'summary': case.goal, 'arguments': arguments})

        if not context['material_notes']:
            source = next(item for item in context['observations']
                          if item.get('name') == 'read_file' and case.quote in json.loads(item['result'])['content'])
            arguments = dict(source_action_id=source['id'], quote=case.quote, finding=case.finding)
            if prepare_note and any(t['name'] == 'record_material_note' for t in context['available_tools']):
                arguments = prepare_note(context, arguments)
            return tool('record_material_note', **arguments)
        loaded = {item['key'] for item in context['loaded_skill_methods']}
        bundled = (context.get('package') or {}).get('name') == case.key
        skill_key = next((s['key'] for s in context['available_skills']
                          if s.get('source_name') == case.skill), case.skill)
        if not loaded:
            return tool('load_skill', skill_key=skill_key)
        if bundled and case.code == 'R12' and not context['working_draft']:
            path = 'skills/technical-report-evidence-review/' + CHECKLIST
            if not any(o.get('name') == 'read_package_resource' for o in context['observations']):
                return tool('read_package_resource', path=path)
        elif not bundled and case.code == 'R12' and not context.get('loaded_skill_resources'):
            return tool('read_package_resource', skill_key='technical-report-evidence-review', path=CHECKLIST)
        draft = context['working_draft']
        if not draft:
            note = context['material_notes'][0]
            title = {'R10': '项目总结', 'R12': '问题单'}.get(case.code, '核对记录')
            body = f"# {case.code} {title}\n\n依据《{note['title']}》“{note['quote']}”。\n\n{note['finding']}"
            return tool('save_markdown', name=f'{case.code}-{title}.md', content=body)
        if case.code == 'R04' and len(context['artifacts']) == 1:
            if bundled and not reviews:
                # 复现实际任务先审主稿、再导出、最后完成清单的顺序。
                return reply({'action': 'reflect', 'summary': '先审主稿',
                              'arguments': {'candidate_file_id': draft['file']['id']}})
            return tool('export_document', file_id=draft['file']['id'], format='docx')
        task = context['tasks'][0]
        if task['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '已生成文件', 'changes': [
                {'task_id': task['id'], 'status': 'completed', 'evidence_action_ids': [draft['action_id']]}]})
        return reply({'action': 'reflect', 'summary': '对照原文审查交付件',
                      'arguments': {'candidate_file_id': draft['file']['id']}})

    return provider


def download(member, file_id):
    response = member.get(f'/api/v1/files/{file_id}/download')
    assert response.status_code == 200
    return response.content


@pytest.fixture
def research_experts(environment, monkeypatch, request):
    admin, member, model, _ = configured(environment, 'api')
    if getattr(request, 'param', None) == 'core':
        from tests.test_bundled_experts import preview, publish
        assert ok(publish(admin, 'core', preview(admin, 'core')))['published'] == 5
        isolated_worker(monkeypatch, environment)
        return member, model
    path = '/api/v1/admin/research-experts'
    plan = ok(admin.get(path + '/preview?scope=all'))
    for step in ('drafts', 'publish'):
        plan = ok(admin.post(f'{path}/{step}', json={'scope': 'all', 'expected_digest': plan['digest']}))
    isolated_worker(monkeypatch, environment)
    return member, model


def run_expert(member, model, owner_engine, monkeypatch, case, files, *, prepare_note=None):
    card = ok(member.get('/api/v1/agents/catalog/' + case.key))
    release_id = card['release_id']
    conversation = ok(member.post('/api/v1/conversations', json={
        'agent_key': case.key, 'model_config_id': model['id'], 'expected_expert_release_id': release_id,
        'client_request_id': str(uuid4())}), 201)
    assert conversation['expert']['release_id'] == release_id
    decisions, reviews = [], []
    mocked(monkeypatch, model_for(case, decisions, reviews, prepare_note))
    run = ok(member.post(f'/api/v1/conversations/{conversation["id"]}/task-runs', json={
        'content': case.goal, 'attachment_ids': files, 'client_request_id': str(uuid4()),
        'expected_expert_release_id': release_id}), 201)
    for _ in range(3):
        work(owner_engine)
        run = get(member, run['id'])
        if run['status'] != 'waiting_tool':
            break
        assert run['state']['pending']['name'] in {'save_markdown', 'export_document'}
        respond(member, run, 'allow_once')
    assert run['status'] == 'completed', (run['last_error_code'], run['events'][-3:])
    assert run['expert']['release_id'] == release_id
    assert run['state']['reviewed'] and len(reviews) == 1
    return run, decisions[0], decisions[-1], reviews[0]


@pytest.mark.parametrize('case', CASES, ids=lambda case: case.code)
@pytest.mark.parametrize('research_experts', ['native', 'core'], indirect=True)
def test_research_expert_attachment_delivery(research_experts, owner_engine, monkeypatch, case):
    member, model = research_experts
    files = [upload(member, name, text.encode())['id'] for name, text in case.materials]
    run, first, last, review = run_expert(member, model, owner_engine, monkeypatch, case, files)
    tools = {item['name'] for item in first['available_tools'] + first['discoverable_tools']}
    bundled = (first.get('package') or {}).get('name') == case.key
    expected = {'list_files', 'read_file', 'record_material_note', 'load_skill', 'save_markdown',
                'read_package_resource' if case.code == 'R12' else 'export_document'}
    if bundled:
        expected.add('read_package_resource')
        if case.code == 'R12':
            expected.add('project_field_check')
    assert tools == expected
    key = (next(s['key'] for s in first['available_skills'] if s.get('source_name') == case.skill)
           if bundled else case.skill)
    assert any(item['key'] == key and (item.get('instructions') or item.get('preloaded'))
               for item in last['loaded_skill_methods'])
    for snapshot in (first, review, run['state']):
        coverage = snapshot['research_coverage']
        assert coverage['manual_review_required']
        assert [(item['file_id'], item['status']) for item in coverage['files']] == [(fid, 'complete') for fid in files]

    # TXT 解析器会在原文前加入段落定位，笔记偏移以带定位的文本为准。
    reads = [json.loads(item['result']) for item in first['observations'] if item.get('name') == 'read_file']
    assert [item['file_id'] for item in reads] == files
    for item, (_, text) in zip(reads, case.materials, strict=True):
        assert text in item['content']
        assert item['visible_range'] == [0, len(item['content'])]
        assert item['source_action_id'] == next(a['id'] for a in run['actions']
            if a['name'] == 'read_file' and a['result']['file_id'] == item['file_id'])
    sources = [s for s in review['sources'] if not s['interpretation']]
    assert [(s['file_id'], s['excerpt']) for s in sources] == [(r['file_id'], r['content']) for r in reads]
    note, = [s for s in review['sources'] if s['interpretation']]
    origin = next(s for s in sources if s['action_id'] == note['source_action_id'])
    assert note['file_id'] == origin['file_id'] and note['sha256'] == origin['sha256']
    assert origin['excerpt'][note['offset']:note['end_offset']] == case.quote == note['excerpt']
    assert note['finding'] == case.finding

    markdown = download(member, review['file']['id'])
    assert last['document_delivery']['candidate_file_id'] == review['file']['id']
    assert last['document_delivery']['latest_action_id'] == last['working_draft']['action_id']
    assert last['closing_save_used'] is False
    assert review['file']['name'] == last['working_draft']['file']['name']
    assert review['file']['name'] in run['state']['final']
    assert hashlib.sha256(markdown).hexdigest() == review['file']['sha256']
    assert markdown.decode() == review['part']['content']
    assert case.quote in markdown.decode() and case.finding in markdown.decode()
    if case.code == 'R04':
        if bundled:
            assert not review['published_exports']
            action, = [a for a in run['actions'] if a['name'] == 'export_document' and a['status'] == 'completed']
            assert action['arguments']['format'] == 'docx'
            artifact = action['result']
            export = {**artifact['file'], 'file_id': artifact['file']['id'],
                      'format': action['arguments']['format'], 'source_sha256': artifact['source_sha256']}
            assert run['state']['final_file_ids'] == [review['file']['id'], export['file_id']]
        else:
            export, = review['published_exports']
        assert export['name'] in run['state']['final']
        assert export['format'] == 'docx' and export['source_sha256'] == review['file']['sha256']
        document = download(member, export['file_id'])
        assert hashlib.sha256(document).hexdigest() == export['sha256']
        with ZipFile(io.BytesIO(document)) as archive:
            assert case.quote in archive.read('word/document.xml').decode()
    if case.code == 'R12':
        assert not review['published_exports']
        if bundled:
            resource, = [a['result'] for a in run['actions'] if a['name'] == 'read_package_resource'
                         and a['status'] == 'completed']
            assert resource['path'] == 'skills/technical-report-evidence-review/' + CHECKLIST and resource['content']
        else:
            assert any(r['path'] == CHECKLIST and r['content'] for r in last['loaded_skill_resources'])
        assert download(member, files[0]) == case.materials[0][1].encode()


def test_summary_handoff_rereads_original_and_preserves_draft(research_experts, owner_engine, monkeypatch):
    """显式交接文件，不把 R10 的动作、笔记或审阅结论当作 R12 的取证记录。"""
    member, model = research_experts
    summary = next(case for case in CASES if case.code == 'R10')
    evidence = upload(member, MEASUREMENT[0], MEASUREMENT[1].encode())['id']
    prior, _, _, delivery = run_expert(member, model, owner_engine, monkeypatch, summary, [evidence])
    draft = delivery['file']['id']
    original = download(member, draft)
    assert summary.finding in original.decode()

    # 完整引文只出现在 E01 中，主稿引用的是较短的实测结果。
    audit = replace(next(case for case in CASES if case.code == 'R12'),
                    goal='用 E01 核查 R10 项目总结的实测结果及版本信息，单独保存问题单',
                    materials=(), quote='D-01 V1 的 I-01 实测为 980 条有效记录',
                    finding='R10 总结未注明数据集版本。实测数量与 E01 第2行一致，建议补录 D-01 V1。')
    current, first, _, review = run_expert(member, model, owner_engine, monkeypatch, audit, [draft, evidence])
    assert current['conversation_id'] != prior['conversation_id']
    assert not first['material_notes'] and not first['working_draft']
    reads = [a for a in current['actions'] if a['name'] == 'read_file' and a['status'] == 'completed']
    assert [a['arguments']['file_id'] for a in reads] == [draft, evidence]
    previous_ids = {a['id'] for a in prior['actions']}
    assert previous_ids.isdisjoint(a['id'] for a in current['actions'])
    sources = [s for s in review['sources'] if not s['interpretation']]
    assert [s['action_id'] for s in sources] == [a['id'] for a in reads]
    assert sources[0]['sha256'] == hashlib.sha256(original).hexdigest()
    assert summary.finding in sources[0]['excerpt'] and MEASUREMENT[1] in sources[1]['excerpt']
    note, = [s for s in review['sources'] if s['interpretation']]
    assert note['file_id'] == evidence and note['source_action_id'] == reads[1]['id']
    assert note['action_id'] not in previous_ids

    issues = review['file']['id']
    assert issues not in {draft, evidence}
    assert audit.finding in download(member, issues).decode()
    assert download(member, draft) == original


def test_material_note_corrects_file_id_then_misquote_before_delivery(research_experts, owner_engine, monkeypatch):
    """同一任务中先误用文件 ID，再误引数量，只有第三次逐字引用才允许落笔。"""
    member, model = research_experts
    case = next(case for case in CASES if case.code == 'R10')
    file_id = upload(member, MEASUREMENT[0], MEASUREMENT[1].encode())['id']
    feedback = []

    def prepare_note(context, arguments):
        feedback.append([obs['rejected_action'] for obs in context['observations']
                         if 'rejected_action' in obs and obs['action']['name'] == 'record_material_note'])
        if len(feedback) == 1:
            return {**arguments, 'source_action_id': file_id}
        if len(feedback) == 2:
            return {**arguments, 'quote': '实测为 1,005 条有效记录'}
        return arguments

    run, _, last, review = run_expert(member, model, owner_engine, monkeypatch, case, [file_id],
                                      prepare_note=prepare_note)
    error = 'TASK_TOOL_ARGUMENTS'
    assert feedback == [[], [error], [error, error]]
    read, = [a for a in run['actions'] if a['name'] == 'read_file']
    note, = [a for a in run['actions'] if a['name'] == 'record_material_note']
    assert note['status'] == 'completed' and note['arguments']['source_action_id'] == read['id'] != file_id
    assert note['arguments']['quote'] == case.quote
    assert [n['action_id'] for n in last['material_notes']] == [note['id']]
    cited, = [source for source in review['sources'] if source['interpretation']]
    assert cited['action_id'] == note['id'] and cited['excerpt'] == case.quote
    delivered = download(member, review['file']['id']).decode()
    assert case.quote in delivered and '1,005' not in delivered
