"""Exercise both delivery choices with a paired test device and a same-name CSV source."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.sandbox.contract import OUTPUT_NAME, TOOL, sha
from tests.test_autonomous_tasks import get, setup, work
from tests.test_connector_service import API, D, metadata, ok, pair
from tests.test_project_workspace_execution import move, space
from tests.test_sandbox_csv import INPUT, OUTPUT, approve, enable, remove_isolated_work_intents, sandbox_runner


class DeviceAPI:
    """Send the packaged connector's download and acknowledgement through FastAPI."""

    def __init__(self, member, headers):
        self.member = member
        self.headers = headers

    def send(self, method, endpoint, *, size=None, body=None):
        if method == 'GET':
            response = self.member.get(D + endpoint, headers=self.headers)
            assert response.status_code == 200 and len(response.content) == size
            return response.content
        assert method == 'POST' and endpoint.endswith('/ack')
        return ok(self.member.post(D + endpoint, headers=self.headers, json=body))


@pytest.mark.parametrize('mode', ['create_only', 'server_only'])
def test_same_name_device_csv_through_approval_and_task_receipt(
        environment, owner_engine, sandbox_runner, tmp_path, monkeypatch, mode):
    admin, member, _, conversation = setup(environment)
    enable(admin, owner_engine, environment)
    project = space(member, '设备统计交付验收')
    ok(move(member, conversation, project, 0))
    project_url = f'{API}/workspaces/{project}'
    connector_url = project_url + '/connector'
    token, binding_id = pair(member, project_url)
    device_headers = {**token, 'X-Haigong-Connector-Capabilities':'create_only_v2'}
    assert not ok(member.post(D + '/poll', headers=device_headers))['jobs']

    root = tmp_path / '合成测点'
    root.mkdir()
    source = root / OUTPUT_NAME
    source.write_bytes(INPUT.encode())
    manifest = metadata(source.name, source.read_bytes())
    ok(member.put(D + '/manifest', headers=device_headers, json={'items':[manifest]}))
    node, = ok(member.get(connector_url + '/files'))['items']
    read = ok(member.post(f"{connector_url}/files/{node['id']}/read", json={'sha256':manifest['sha256']}))
    original = ok(member.put(f"{D}/jobs/{read['job_id']}/content", headers=device_headers,
                             files={'file':(source.name, source.read_bytes(), 'text/csv')}))
    assert original['status'] == 'synced'

    selection = {'kind':'tool', 'key':TOOL, 'delivery_mode':mode}
    # Explicitly selecting this synchronized attachment previously supplied an overwrite baseline.
    attachments = [original['file_id']] if mode == 'create_only' else []
    if mode == 'server_only':
        selection['source'] = {'kind':'local_node', 'node_id':node['id'], 'sha256':manifest['sha256']}
    run = ok(member.post(f'{API}/conversations/{conversation}/task-runs', json={
        'content':'统计合成测点', 'client_request_id':str(uuid4()), 'attachment_ids':attachments,
        'selection':selection}))
    work(owner_engine)
    pending = get(member, run['id'])
    assert pending['status'] == 'waiting_tool'
    assert pending['state']['pending']['arguments']['delivery_mode'] == mode
    assert not ok(member.get(connector_url + '/writes'))['items']
    approve(member, pending)
    work(owner_engine)

    complete = get(member, run['id'])
    assert complete['status'] == 'completed', complete['last_error_code']
    assert complete['sandbox']['phase'] == 'published'
    result_id, = complete['state']['final_file_ids']
    assert result_id != original['file_id']
    assert member.get(f'{API}/files/{result_id}/download').content == OUTPUT
    assert member.get(f"{API}/files/{original['file_id']}/download").content == INPUT.encode()
    artifact, = ok(member.get(project_url + '/entries', params={'artifacts':True}))['items']
    assert artifact['file_id'] == result_id
    jobs = ok(member.post(D + '/poll', headers=device_headers))['jobs']

    if mode == 'server_only':
        assert complete['sandbox']['delivery_status'] == 'server_only'
        assert not jobs and not ok(member.get(connector_url + '/writes'))['items']
        assert source.read_bytes() == INPUT.encode()
        assert list(root.iterdir()) == [source]
        return

    job, = jobs
    assert complete['sandbox']['delivery_status'] == 'pending'
    assert job['id'] == complete['sandbox']['delivery_job_id']
    assert job['kind'] == 'write' and job['delivery_mode'] == 'create_only'
    assert job['base_sha256'] is None and job['relative_path'] == source.name
    assert job['sha256'] == sha(OUTPUT) and job['size_bytes'] == len(OUTPUT)

    package = Path(__file__).resolve().parents[2] / 'frontend/public/downloads/haigong-directory-connector.pyz'
    monkeypatch.syspath_prepend(str(package))
    import workspace_connector as device

    state = device.State(tmp_path / '临时设备状态')
    row = {'id':binding_id, 'root_path':str(root), 'root_identity':json.dumps(device.disk.directory_identity(root))}
    device._sync_job(state, row, DeviceAPI(member, device_headers), job, {'.csv'}, len(OUTPUT))
    received = get(member, run['id'])
    status = received['sandbox']
    assert received['status'] == 'completed' and received['state']['final_file_ids'] == [result_id]
    assert status['delivery_status'] == 'conflict' and status['delivery_job_id'] == job['id']
    copy = root / status['actual_path']
    assert copy != source and job['id'][:8] in copy.name
    assert source.read_bytes() == INPUT.encode() and copy.read_bytes() == OUTPUT
    assert set(root.iterdir()) == {source, copy}
    recorded, = ok(member.get(connector_url + '/writes'))['items']
    assert (recorded['actual_path'], recorded['sha256'], recorded['size_bytes']) == (copy.name, sha(OUTPUT), len(OUTPUT))
    assert not ok(member.post(D + '/poll', headers=device_headers))['jobs']
