"""在隔离组织用原模型和能力包重跑六个曾失败的评测用例，记录恢复结果。"""
import hashlib
import json
from pathlib import Path
import time
import logging
import argparse
from uuid import UUID, uuid4
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.core.config import get_settings
from app.core.security import hash_password
from app.core.secrets import decrypt_api_key
from app.models.catalog import Agent
from app.models.capability_packages import CapabilityPackage
from app.models.entities import ModelConfig
from app.models.evaluations import EvaluationRun, EvaluationDataset
from app.services import definition_catalog as definitions
from app.bootstrap import PERMISSIONS
from tests.conftest import environment
from tests.test_workbuddy_runtime import import_archive


# 读取命令行参数并执行真实评测恢复场景。
def main():
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser()
    parser.add_argument('--case-id', choices=['heatwave-claims'])
    parser.add_argument('--artifact-prefix', default='evaluation-recovery-live')
    args = parser.parse_args()
    assert args.artifact_prefix.replace('-', '').isalnum()
    root = Path(__file__).resolve().parents[2]
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
    with Session(engine) as db:
        original = db.get(EvaluationRun, UUID('dc650260-201f-4d01-b0ab-d497f899adb2'))
        assert original is not None and original.status == 'completed'
        source = db.get(Agent, original.agent_id)
        source_profile = definitions.snapshot(db, source, {p[0] for p in PERMISSIONS})
        assert source_profile['instructions'] == original.snapshot['profile']['instructions']
        assert [(v['key'],v['instructions']) for v in source_profile['skills']] == [(v['key'],v['instructions']) for v in original.snapshot['profile']['skills']]
        package = db.get(CapabilityPackage, source.package_id)
        archive, namespace = bytes(package.archive_data), package.namespace
        model = db.get(ModelConfig, original.model_id)
        assert model.model_name == 'deepseek-ai/DeepSeek-V4-Flash'
        original_dataset = db.get(EvaluationDataset, original.dataset_id)
        draft = dict(name=original_dataset.name + ' · 修复验证', description=original_dataset.description, cases=original_dataset.cases)
        assert len(draft['cases']) == 6
        if args.case_id:
            draft['cases'] = [v for v in draft['cases'] if v['id'] == args.case_id]
        original_config = dict(original.config)
        body = {key: getattr(model, key) for key in ('name','provider','model_type','base_url','model_name','temperature','max_tokens','context_window_tokens')}
        body.update(is_default=True, api_key=decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else '')
        provenance = dict(original_run_id=str(original.id), original_dataset_hash=original_dataset.manifest_hash, source_agent_id=str(source.id), source_model_id=str(model.id), package_sha256=package.sha256,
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
        dataset = client.post('/api/v1/evaluations/datasets', json=draft)
        assert dataset.status_code == 201
        created = client.post('/api/v1/evaluations/runs', json=dict(client_request_id=str(uuid4()),dataset_id=dataset.json()['id'],
            agent_id=expert['id'],model_id=model_response.json()['id'],title='海工审稿专家·DeepSeek故障修复验证',
            **{**original_config, 'model_timeout_seconds': 600}))
        assert created.status_code == 201, created.status_code
        ident = created.json()['id']
        marker = dict(run_id=ident,expert=source_profile['name'],model=body['name'],
            mode='real_configured_model_isolated_org_exact_imported_expert',state='running',provenance=provenance)
        state_path = root/('artifacts/' + args.artifact_prefix + '-state.json')
        state_path.write_text(json.dumps(marker,ensure_ascii=False,indent=2),encoding='utf-8')
        print('Real evaluation queued:',ident,flush=True)
        last = None
        last_finished = -1
        last_auth = time.monotonic()
        for _ in range(1520):
            if time.monotonic() - last_auth >= 300:
                client = env.client('one_admin')
                last_auth = time.monotonic()
            response = client.get('/api/v1/evaluations/runs/'+ident)
            if response.status_code == 401:
                client = env.client('one_admin')
                last_auth = time.monotonic()
                response = client.get('/api/v1/evaluations/runs/'+ident)
            assert response.status_code == 200, response.status_code
            result = response.json()
            state = (result['status'],result['metrics']['finished'],result['metrics']['calls'])
            if state != last:
                marker.update(state=result['status'], metrics=result['metrics'], trials=result.get('trials', []))
                state_path.write_text(json.dumps(marker,ensure_ascii=False,indent=2),encoding='utf-8')
                print('State:',state,flush=True)
                for trial in result.get('trials', []):
                    if trial['status'] in ('failed','completed'):
                        print('Trial:',trial['case_id'],trial['status'],trial['outcome'],trial['error_code'],flush=True)
                last = state
            if result['metrics']['finished'] != last_finished:
                snapshot_report = client.get('/api/v1/evaluations/runs/'+ident+'/report')
                assert snapshot_report.status_code == 200, snapshot_report.status_code
                saved = snapshot_report.json()
                saved['validation_provenance'] = provenance
                (root/('artifacts/' + args.artifact_prefix + '-report.json')).write_text(json.dumps(saved,ensure_ascii=False,indent=2),encoding='utf-8')
                last_finished = result['metrics']['finished']
            if result['status'] in ('completed','failed','cancelled'):
                report = client.get('/api/v1/evaluations/runs/'+ident+'/report').json()
                report['validation_provenance'] = provenance
                (root/('artifacts/' + args.artifact_prefix + '-report.json')).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
                marker.update(state=result['status'],verdict=result['verdict'],metrics=result['metrics'])
                state_path.write_text(json.dumps(marker,ensure_ascii=False,indent=2),encoding='utf-8')
                print('Result:',result['status'],result['verdict'],json.dumps(result['metrics'],ensure_ascii=False),flush=True)
                return
            time.sleep(5)
        raise RuntimeError('Acceptance deadline reached')
    finally:
        if ident:
            client = env.client('one_admin')
            client.post('/api/v1/evaluations/runs/'+ident+'/cancel')
        next(fixture, None)
        engine.dispose()


if __name__ == '__main__':
    main()
