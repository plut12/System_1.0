"""检查旧专家下线后的目录、调用拦截和历史读取。"""
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.catalog import Agent
from app.models.entities import Organization
from app.modules.academic.seeding import seed_academic
from app.services.definition_catalog import seed_definitions
from tests.legacy_experts import seed_academic_experts
from tests.test_chat_runs import configured
from tests.test_manuscript_agent import body

RETIRED_KEYS = {
    'manuscript', 'academic-proposal', 'academic-review', 'academic-paper',
    'academic-grant', 'academic-revision',
}


def test_organization_initialization_does_not_install_retired_experts(owner_engine):
    with Session(owner_engine) as db:
        org = Organization(slug=f'expert-seed-test-{uuid4().hex}', name='初始化验收组织')
        db.add(org)
        db.flush()
        for _ in range(2):
            seed_definitions(db, org.id)
            seed_academic(db, org.id)
        assert not db.scalars(select(Agent).where(Agent.org_id == org.id)).all()


def test_retired_experts_leave_catalogs_and_keep_history(environment, owner_engine):
    admin, member, model, _ = configured(environment)
    org = environment.accounts['one_admin'].org_id
    with Session(owner_engine) as db, db.begin():
        seed_academic_experts(db, org)

    api = '/api/v1'
    catalog = f'{api}/agents/catalog'
    legacy = {item['key']: item['id'] for item in member.get(catalog).json()['items']}
    assert set(legacy) == RETIRED_KEYS
    custom = admin.post(f'{api}/admin/agents', json={'key': 'project-advisor', 'name': '项目顾问',
        'executor_key': 'workbuddy', 'instructions': '根据项目资料回答', 'is_enabled': True})
    assert custom.status_code == 201, custom.text
    assert member.post(f'{api}/capability-library/agents/{legacy["manuscript"]}').status_code == 200

    manuscript = member.post(f'{api}/conversations', json={'agent_key': 'manuscript'}).json()
    run = member.post(f'{api}/agents/manuscript/runs', json=body(model, conversation_id=manuscript['id']))
    assert run.status_code == 201, run.text
    run_url = f'{api}/agents/runs/{run.json()["run_id"]}'
    assert member.post(f'{run_url}/cancel').status_code == 200
    template = next(item for item in member.get(f'{api}/academic/templates').json()['items'] if item['task'] == 'proposal')
    project = member.post(f'{api}/academic/projects', json={
        'template_version_id': template['version_id'], 'title': '已有开题项目', 'fields': {}, 'target_length': 2000,
    })
    assert project.status_code == 201, project.text
    project_url = f'{api}/academic/projects/{project.json()["id"]}'

    with Session(owner_engine) as db, db.begin():
        updated = db.execute(update(Agent).where(Agent.org_id == org, Agent.is_builtin,
            Agent.key.in_(RETIRED_KEYS)).values(deleted_at=datetime.now(UTC)))
        assert updated.rowcount == 6

    assert [agent['key'] for agent in member.get(catalog).json()['items']] == ['project-advisor']
    assert [agent['key'] for agent in admin.get(f'{api}/admin/agents').json()['items']] == ['project-advisor']
    assert member.get(f'{api}/capability-library').json()['items'] == []
    assert member.get(f'{api}/conversations/options').json()['knowledge_academic_handoff'] is False
    assert all(not item['available'] for item in member.get(f'{api}/academic/templates').json()['items'])
    for key in RETIRED_KEYS:
        assert member.post(f'{api}/conversations', json={'agent_key': key}).status_code == 409
        options = member.get(f'{api}/agents/manuscript/options', params={'agent_key': key}).json()
        assert options['agent_retired'] and not options['can_create']
    assert member.post(f'{api}/agents/manuscript/runs', json=body(model)).status_code == 409
    assert member.get(f'{api}/conversations/{manuscript["id"]}').status_code == 200
    assert member.get(run_url).json()['retry_blocked_code'] == 'AGENT_RETIRED'
    assert member.post(f'{run_url}/retry').status_code == 409
    assert member.get(project_url).json()['title'] == '已有开题项目'
    assert member.get(f'{project_url}/conversation').status_code == 200
