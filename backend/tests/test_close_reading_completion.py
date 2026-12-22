"""The paper reader delivers the exact reviewed report across worker restarts."""
import copy
import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.tasks import TaskAction, TaskRun
from app.services import task_runs
from tests.test_autonomous_tasks import get, reply, work
from tests.test_chat_runs import configured, mocked
from tests.test_workbuddy_runtime import expert_conversation, import_archive


@pytest.mark.parametrize('scenario', ['current', 'checkpoint', 'changed_plan', 'changed_report', 'partial_source'])
def test_close_reading_publishes_only_a_current_review(environment, owner_engine, monkeypatch, scenario):
    admin, member, model, _ = configured(environment, 'api')
    root = Path(__file__).resolve().parents[2]
    source = next((root / '科研专家').rglob('07-lab-close-reading.zip'))
    key = import_archive(admin, source.read_bytes(), 'lab-close-reading')['agents'][0]['key']
    conversation = expert_conversation(member, model, key)
    attachment = member.post('/api/v1/files', files={'file': ('论文原件.txt',
        '方法从查询得到分数。表一报告对照结果。'.encode(), 'text/plain')})
    assert attachment.status_code == 201
    created = member.post(f'/api/v1/conversations/{conversation}/task-runs', json={
        'content': '精读附件并在会话中交付报告', 'client_request_id': str(uuid4()),
        'attachment_ids': [attachment.json()['id']]})
    assert created.status_code == 201
    ident = created.json()['id']
    report = '## 精读报告\n\n方法将查询映射为分数，表一给出对照结果。'
    calls = []

    def provider(request):
        instruction = json.loads(request.content)['messages'][0]['content']
        calls.append(instruction)
        if len(calls) > 2:
            raise ModelCallError('AGENT_MODEL_TIMEOUT', '受控旧版收尾故障')
        if '独立交付检查员' in instruction:
            return reply({'passed': True, 'findings': [], 'next_action': '在会话交付'})
        return reply({'action': 'reflect', 'summary': '检查附件精读报告', 'arguments': {'candidate': report}})

    mocked(monkeypatch, provider)
    with monkeypatch.context() as previous_worker:
        if scenario != 'current':
            previous_worker.setattr(task_runs, '_complete_close_reading_review', lambda *args: False)
        work(owner_engine)
    if scenario == 'current':
        assert len(calls) == 2
    else:
        checkpoint = get(member, ident)
        assert checkpoint['status'] == 'failed' and checkpoint['state']['reviewed']
        assert checkpoint['state']['tasks'][0]['status'] == 'running'
        assert len(calls) == 3
        with Session(owner_engine) as db, db.begin():
            run = db.get(TaskRun, UUID(ident))
            state = copy.deepcopy(run.state)
            if scenario == 'changed_plan':
                state.update(plan_version=2, approved_version=2)
            elif scenario == 'changed_report':
                state['reviewed_content'] += '\n未审改写。'
            elif scenario == 'partial_source':
                read = db.scalar(select(TaskAction).where(TaskAction.run_id == run.id, TaskAction.name == 'read_file'))
                read.result = {**read.result, 'total_characters': read.result['total_characters'] + 1}
            run.state = state
        retried = member.post(f'/api/v1/task-runs/{ident}/retry')
        assert retried.status_code == 200
        work(owner_engine)
    result = get(member, ident)
    if scenario in {'current', 'checkpoint'}:
        assert result['status'] == 'completed'
        assert result['state']['tasks'][0]['status'] == 'completed'
        assert result['state']['final'] == report
        assert [row['name'] for row in result['actions']] == ['read_file', 'reflect']
        assert sum(item['type'] == 'completed' for item in result['events']) == 1
        assert member.get(f'/api/v1/conversations/{conversation}/messages').json()['items'][-1]['content'] == report
        assert len(calls) == (2 if scenario == 'current' else 3)
    else:
        assert result['status'] == 'failed' and result['state']['tasks'][0]['status'] == 'running'
        assert not result['state'].get('final') and len(calls) == 4
