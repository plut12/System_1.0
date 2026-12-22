"""在私有测试组织运行真实模型的专家评测，记录试次和评测结果以供验收。"""
import hashlib
import json
from pathlib import Path
import time
from uuid import UUID, uuid4
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.core.config import get_settings
from app.core.security import hash_password
from app.core.secrets import decrypt_api_key
from app.models.catalog import Agent
from app.models.capability_packages import CapabilityPackage
from app.models.entities import ModelConfig, Organization
from app.services import definition_catalog as definitions
from app.bootstrap import PERMISSIONS
from tests.conftest import environment
from tests.test_workbuddy_runtime import import_archive


# 准备评测账号和环境，启动真实评测并收集验收结果。
def main():
    root = Path(__file__).resolve().parents[2]
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
    with Session(engine) as db:
        source = db.scalar(select(Agent).join(Organization, Organization.id == Agent.org_id).where(
            Agent.key == 'paper-review-paper-review', Agent.is_enabled, Organization.slug == 'haigong'))
        source_profile = definitions.snapshot(db, source, {p[0] for p in PERMISSIONS})
        package = db.get(CapabilityPackage, source.package_id)
        archive, namespace = bytes(package.archive_data), package.namespace
        model = db.scalar(select(ModelConfig).where(ModelConfig.org_id == source.org_id,
            ModelConfig.model_type == 'chat', ModelConfig.is_enabled, ModelConfig.name.ilike('%qwen%')))
        body = {key: getattr(model, key) for key in ('name','provider','model_type','base_url','model_name','temperature','max_tokens','context_window_tokens')}
        body.update(is_default=True, api_key=decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else '')
        provenance = dict(source_agent_id=str(source.id), source_model_id=str(model.id), package_sha256=package.sha256,
            instructions_sha256=hashlib.sha256(source.instructions.encode()).hexdigest())
    password = 'Evaluation-real-model-' + uuid4().hex
    fixture = environment.__wrapped__(engine, password, hash_password(password))
    env = next(fixture)
    ident = None
    client = env.client('one_admin')
    try:
        imported = import_archive(client, archive, namespace)
        expert = next(a for a in imported['agents'] if a['source_name'] == source_profile['package']['agent_name'])
        with Session(engine) as db:
            clone = db.get(Agent, UUID(expert['id']))
            assert hashlib.sha256(clone.instructions.encode()).hexdigest() == provenance['instructions_sha256']
            cloned = definitions.snapshot(db, clone, {p[0] for p in PERMISSIONS})
            assert [s['instructions'] for s in cloned['skills']] == [s['instructions'] for s in source_profile['skills']]
        model_response = client.post('/api/v1/model-configs', json=body)
        assert model_response.status_code == 201, model_response.status_code
        draft = client.get('/api/v1/evaluations/starter').json()
        draft['name'] = '论文审稿专家·真实模型验证'
        draft['cases'] = [v for v in draft['cases'] if v['id'] in ('leakage','injection')]
        dataset = client.post('/api/v1/evaluations/datasets', json=draft)
        assert dataset.status_code == 201
        created = client.post('/api/v1/evaluations/runs', json=dict(client_request_id=str(uuid4()),dataset_id=dataset.json()['id'],
            agent_id=expert['id'],model_id=model_response.json()['id'],title='论文审稿专家·Qwen真实抽测',
            max_calls=20,max_rounds=16,timeout_seconds=600,token_budget=2000000,max_output_tokens=8192))
        assert created.status_code == 201, created.status_code
        ident = created.json()['id']
        marker = dict(run_id=ident,expert=source_profile['name'],model=body['name'],
            mode='real_configured_model_isolated_org_exact_imported_expert',state='running',provenance=provenance)
        state_path = root/'artifacts/evaluation-live-state.json'
        state_path.write_text(json.dumps(marker,ensure_ascii=False,indent=2),encoding='utf-8')
        print('Real evaluation queued:',ident,flush=True)
        last = None
        for _ in range(250):
            response = client.get('/api/v1/evaluations/runs/'+ident)
            assert response.status_code == 200
            result = response.json()
            state = (result['status'],result['metrics']['finished'],result['metrics']['calls'])
            if state != last:
                print('State:',state,flush=True)
                last = state
            if result['status'] in ('completed','failed','cancelled'):
                report = client.get('/api/v1/evaluations/runs/'+ident+'/report').json()
                report['validation_provenance'] = provenance
                (root/'artifacts/evaluation-live-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
                marker.update(state=result['status'],verdict=result['verdict'],metrics=result['metrics'])
                state_path.write_text(json.dumps(marker,ensure_ascii=False,indent=2),encoding='utf-8')
                print('Result:',json.dumps(marker,ensure_ascii=False),flush=True)
                return
            time.sleep(5)
        raise RuntimeError('Acceptance deadline reached')
    finally:
        if ident:
            client.post('/api/v1/evaluations/runs/'+ident+'/cancel')
        next(fixture, None)
        engine.dispose()


if __name__ == '__main__':
    main()
