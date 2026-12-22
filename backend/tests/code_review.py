"""Opt-in local smoke test. Creates only one disposable database and a synthetic organization."""

import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings


def ensure(cond):
    if not cond:
        raise RuntimeError('isolated check precondition failed')


def run(*command, env):
    proc = subprocess.run([sys.executable, '-u', *command], env=env, capture_output=True, timeout=1100)
    for line in proc.stdout.decode('utf8', errors='replace').splitlines():
        if re.fullmatch(r'REVIEW [a-zA-Z_0-9 ]{1,120}', line):
            print(line, flush=True)
        if re.fullmatch(r'[\d., ]+(?:failed, )?\d+ passed[\w., ]*', line) or re.fullmatch(
            r'FAILED tests/test_\w+\.py::test_\w+', line
        ):
            print('REVIEW', line, flush=True)
    if proc.returncode:
        for line in proc.stderr.decode('utf8', errors='replace').splitlines():
            frame = re.match(r'  File ".*[\\/]([a-zA-Z_0-9]+\.py)", line (\d+), in (\w+|<module>)', line)
            error = line.partition(':')[0]
            if frame:
                print(*frame.groups())
            elif re.fullmatch(
                r'[\w.]+(Exception|Error|Violation|Column|Table|Object|Privilege|Definition)', error
            ):
                print(error)
        raise RuntimeError('isolated check failed')


def main():
    from app.integrations.storage import object_storage

    s = get_settings()
    ensure(Path('alembic.ini').is_file() and not s.sandbox_production and s.environment == 'development')
    ensure(s.minio_endpoint in ('127.0.0.1:19000', 'localhost:19000'))
    url = make_url(s.migration_database_url)
    name = 'sandbox_review_' + uuid.uuid4().hex
    org = uuid.uuid4()
    ensure(re.fullmatch('sandbox_review_[a-f0-9]{32}', name))
    env = {
        **os.environ,
        'TEST_DB': name,
        'TEST_ORG': str(org),
        'PYTHONIOENCODING': 'utf-8',
        'ALLOWED_ORIGINS': '["http://127.0.0.1:15173"]',
        'NO_PROXY': '127.0.0.1,localhost',
    }
    for key in (
        'database_url',
        'agent_worker_database_url',
        'migration_database_url',
        'memory_worker_database_url',
        'rag_worker_database_url',
    ):
        source = getattr(s, key)
        if source:
            current = make_url(source)
            ensure(
                current.host in ('localhost', '127.0.0.1')
                and current.port == 15432
                and current.database == url.database
                and not current.query
            )
            env[key.upper()] = current.set(database=name).render_as_string(hide_password=False)
    storage = object_storage()
    prefixes = (str(org) + '/', f'tasks/{org}/', f'code-v3/{org}/')

    def objects():
        return [
            f.object_name for x in prefixes for f in storage.list_objects(s.minio_bucket, prefix=x, recursive=True)
        ]

    ensure(not objects())
    engine = create_engine(url, hide_parameters=True)
    with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as cn:
        cn.exec_driver_sql(f'CREATE DATABASE "{name}"')
        try:
            run('-m', 'alembic', 'upgrade', 'head', env=env)
            print('REVIEW migrated', flush=True)
            if sys.argv[1:] == ['--regression']:
                run(
                    '-m',
                    'pytest',
                    '-q',
                    '--tb=no',
                    '--disable-warnings',
                    '-p',
                    'no:cacheprovider',
                    'tests/test_code_boundaries.py',
                    'tests/test_code_loop.py',
                    'tests/test_code_client.py',
                    'tests/test_code_runner_v3.py',
                    'tests/test_sandbox_db_check.py',
                    'tests/test_sandbox_runner_v2.py',
                    'tests/test_sandbox_production.py',
                    'tests/test_sandbox_probe.py',
                    'tests/test_sandbox_node.py',
                    env=env,
                )
            else:
                run('-m', 'tests.code_review', '--child', env=env)
        finally:
            try:
                for key in objects():
                    ensure(key.startswith(prefixes) and '..' not in key)
                    storage.remove_object(s.minio_bucket, key)
                ensure(not objects())
                print('REVIEW objects removed', flush=True)
            finally:
                cn.exec_driver_sql(f'DROP DATABASE "{name}"')
                ensure(not cn.scalar(text('select count(*) from pg_database where datname=:n'), dict(n=name)))
                print('REVIEW database removed', flush=True)


def child():
    import tempfile
    import threading
    import time
    import secrets
    import uvicorn
    from app.sandbox.code_runner import Engine, create_app

    s = get_settings()
    ensure(os.environ['TEST_DB'] == make_url(s.database_url).database)
    ensure(re.fullmatch('sandbox_review_[a-f0-9]{32}', os.environ['TEST_DB']))
    image = os.environ['CODE_REVIEW_IMAGE']
    ensure(re.fullmatch('sha256:[0-9a-f]{64}', image))
    key = secrets.token_hex(32)
    with tempfile.TemporaryDirectory(prefix='sandbox_review_') as tmp:

        class ReviewNode(Engine):
            def initialize(self):
                try:
                    super().initialize()
                except Exception as error:
                    print('REVIEW runner startup', type(error).__name__)
                    raise

        node = ReviewNode(Path(tmp) / 'sandbox', image, production=False)
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(node, key),
                host='127.0.0.1',
                port=0,
                log_level='critical',
                access_log=False,
                log_config=None,
            )
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(900):
                if server.started or not thread.is_alive():
                    break
                time.sleep(0.1)
            ensure(server.started)
            port = server.servers[0].sockets[0].getsockname()[1]
            s.sandbox_code_url = f'http://127.0.0.1:{port}'
            s.sandbox_code_model_urls = ['http://127.0.0.1:11434']
            s.sandbox_code_token = key
            s.sandbox_code_image = image
            s.sandbox_code_ledger_id = node.ledger_id
            s.sandbox_code_accept_new = True
            print('REVIEW temporary runner ready')
            flow()
        finally:
            server.should_exit = True
            thread.join(100)
            ensure(not thread.is_alive())
            if node.ledger_id:
                with node.connection() as db:
                    unfinished = db.execute('SELECT id FROM attempts WHERE cleaned=0').fetchall()
                for row in unfinished:
                    for _ in range(3):
                        if node.cleanup(row['id']):
                            break
                        time.sleep(1)
                    else:
                        raise AssertionError('temporary Docker resources not released')
                for kind in (['ps', '-a'], ['volume', 'ls']):
                    raw = subprocess.check_output(
                        ['docker', *kind, '--filter', 'label=io.haigong.sandbox.ledger=' + node.ledger_id, '-q']
                    )
                    ensure(not raw.strip())
                print('REVIEW no leftover containers or volumes')


def flow():
    import os, re, asyncio, logging, secrets
    from uuid import UUID, uuid4
    from sqlalchemy import create_engine, text, select
    from sqlalchemy.orm import Session
    from sqlalchemy.engine import make_url
    from app.core.config import get_settings
    from app.core.security import hash_password
    from app.bootstrap import PERMISSIONS, BUILTIN
    from app.models.entities import (
        Organization,
        Permission,
        Role,
        RolePermission,
        User,
        Membership,
        MembershipRole,
    )
    from app.main import app
    from app.workers import task_worker
    from app.modules.agents import sandbox_execution as execution
    from fastapi.testclient import TestClient

    logging.disable(logging.CRITICAL)
    s = get_settings()
    name = os.environ['TEST_DB']
    orgid = UUID(os.environ['TEST_ORG'])
    assert re.fullmatch('sandbox_review_[0-9a-f]{32}', name)
    for uri in (s.database_url, s.agent_worker_database_url, s.migration_database_url):
        ensure(make_url(uri).database == name)
    owner = create_engine(s.migration_database_url, hide_parameters=True)
    queue = create_engine(s.agent_worker_database_url, hide_parameters=True)
    slug = 'check-' + uuid4().hex[:10]
    user = 'review' + uuid4().hex[:10]
    pw = secrets.token_hex(20)
    with Session(owner) as db, db.begin():
        assert db.scalar(text('select current_database()')) == name and not db.scalar(select(Organization.id))
        db.add(
            Organization(id=orgid, slug=slug, name='Local check', execution_policy={'allow_sandbox_compute': True})
        )
        for code, label, module in PERMISSIONS:
            if not db.get(Permission, code):
                db.add(Permission(code=code, name=label, module=module))
        u = User(username=user, display_name='Test', password_hash=hash_password(pw))
        db.add(u)
        db.flush()
        role = Role(org_id=orgid, code='admin', name='Admin', is_builtin=True)
        m = Membership(org_id=orgid, user_id=u.id)
        db.add_all([m, role])
        db.flush()
        db.add_all(
            [
                RolePermission(org_id=orgid, role_id=role.id, permission_code=x)
                for x in [*BUILTIN['admin'][1], 'execution:sandbox_code']
            ]
        )
        db.add(MembershipRole(org_id=orgid, membership_id=m.id, role_id=role.id))
    print('REVIEW seeded')

    def check(resp):
        if not resp.is_success:
            print('REVIEW response', resp.status_code)
            code = resp.json().get('error', {}).get('code', '')
            if re.fullmatch('[A-Z_]+', code):
                print('REVIEW', code)
            raise AssertionError()
        return resp.json()

    with TestClient(app, headers={'Origin': 'http://127.0.0.1:15173'}, base_url='https://testserver') as api:

        def post(path, **kw):
            return check(api.post('/api/v1/' + path, **kw))

        api.headers['Authorization'] = (
            'Bearer ' + post('auth/login', json=dict(username=user, password=pw, org_slug=slug))['access_token']
        )
        from app.modules.agents import code_loop
        from app.models.tasks import CodePolicy, CodeScript, SandboxWork
        from app.sandbox import code_contract as cc
        import io
        import openpyxl

        model = post(
            'model-configs',
            json=dict(
                name='Local review',
                model_type='chat',
                provider='ollama',
                base_url=s.sandbox_code_model_urls[0],
                model_name='qwen3.5:9b',
                max_tokens=4096,
                context_window_tokens=16384,
                temperature=0,
                is_default=True,
            ),
        )

        def catalog():
            return {t['key'] for t in check(api.get('/api/v1/tools'))}

        assert 'sandbox_code' not in catalog()
        with Session(owner) as db, db.begin():
            db.add(CodePolicy(org_id=orgid, enabled=True, model_config_id=UUID(model['id'])))
        assert 'sandbox_code' in catalog()
        print('REVIEW login catalog ok')
        conv = post('conversations', json=dict(title='Test only'))['id']
        check(api.patch('/api/v1/conversations/' + conv + '/mode', json={'chat_mode': 'plan'}))
        files = [
            post('files/chat-attachments', files={'file': (f'sample{index}.csv', raw, 'text/csv')})['id']
            for index, raw in enumerate((b'amount\n17\n39\n', b'amount\n28\n16\n'))
        ]
        content = (
            '用 pandas 将两份 CSV 的 amount 列纵向拼接，所有数据求一个总和。'
            '输出 summary.xlsx，严格只含两格，A1 为 total，A2 为全部数据的总和数字，不写索引。'
            '用 matplotlib 给拼接后的每个数据画一根柱子，按行序号绘制柱状图，输出 chart.png。'
            '只交付上述两个文件。'
        )
        checks = [dict(name='summary.xlsx', rows=1, columns=1), dict(name='chart.png')]
        body = dict(
            content=content,
            client_request_id=str(uuid4()),
            attachment_ids=files,
            code_mode='requested',
            code_checks=checks,
        )
        create_path = 'conversations/' + conv + '/task-runs'
        waiting = post(create_path, json=body)
        assert post(create_path, json=body)['id'] == waiting['id']
        assert api.post('/api/v1/' + create_path, json={**body, 'code_checks': checks[1:]}).status_code == 409
        assert waiting['state']['pending']['arguments']['checks'] == checks
        url = 'task-runs/' + waiting['id']
        assert waiting['status'] == 'waiting_tool'
        assert not asyncio.run(task_worker.process_one(queue))

        def approve(waiting, decision):
            post(
                url + '/respond',
                json=dict(
                    revision=waiting['revision'],
                    decision=decision,
                    confirmation_digest=waiting['state']['pending']['confirmation_digest'],
                ),
            )

        def work():
            for _ in range(12):
                assert asyncio.run(task_worker.process_one(queue))
                res = check(api.get('/api/v1/' + url))
                print('REVIEW', res['status'], res.get('last_error_code') or 'ok')
                if res.get('last_error_details'):
                    for key, value in res['last_error_details'].items():
                        if key in {
                            'stage',
                            'exception_type',
                            'exception_class',
                            'reason_code',
                            'phase',
                        } and re.fullmatch(r'\w+', str(value)):
                            print('REVIEW', key, value)
                print('REVIEW scripts', len(res['code']['versions']), res['code']['error'] or 'ok')
                for action in res['actions']:
                    if action['name'] == 'run_python' and action['status'] == 'failed':
                        print('REVIEW failed line', action['result'].get('error_line') or 0)
                if res['code']['unknown']:
                    closure = api.post('/api/v1/' + url + '/sandbox/reconcile')
                    print('REVIEW reconciliation', closure.status_code)
                if res['status'] != 'queued':
                    return res
            raise AssertionError()

        assert (
            api.post(
                '/api/v1/' + url + '/respond',
                json=dict(revision=waiting['revision'], decision='allow_code_task', confirmation_digest='0' * 64),
            ).status_code
            == 409
        )
        repair = os.environ.get('CODE_REVIEW_REPAIR') == '1'
        if repair:
            # Insert a deterministic schema error once, before hashing, encryption
            # and per-version approval. Every model request still uses local Ollama.
            decide = code_loop.decide
            injected = []

            async def first_key_error(snapshot):
                decision = await decide(snapshot)
                if not injected and decision['action'] == 'run_python':
                    injected.append(True)
                    decision['source'] = (
                        'import pandas as pd\n'
                        "pd.read_csv('/input/f001.csv')['unavailable_column']\n" + decision['source']
                    )
                return decision

            code_loop.decide = first_key_error
        approve(waiting, 'allow_code_step' if repair else 'allow_code_task')
        with queue.connect() as legacy:
            assert not legacy.scalar(text('select count(*) from task_jobs'))
            legacy.scalar(text("select set_config('app.code_protocol','3',true)"))
            assert legacy.scalar(text('select count(*) from task_jobs')) == 1
        print('REVIEW old dispatcher excluded')
        done = work()
        if repair:
            approved = []
            while done['status'] == 'waiting_tool':
                pending = done['state']['pending']
                assert pending['name'] == 'run_python' and pending['arguments']['version'] == len(approved) + 1
                version = pending['arguments']['version']
                script = check(api.get('/api/v1/' + url + '/code/scripts/' + str(version)))
                digest = cc.sha(script['source'].encode())
                assert digest == pending['arguments']['sha256'] and digest not in approved
                assert not asyncio.run(task_worker.process_one(queue))
                approved.append(digest)
                approve(done, 'allow_once')
                stale = dict(
                    revision=done['revision'],
                    decision='allow_once',
                    confirmation_digest=pending['confirmation_digest'],
                )
                assert api.post('/api/v1/' + url + '/respond', json=stale).status_code == 409
                done = work()
            assert len(approved) >= 2 and injected
            actions = [a for a in done['actions'] if a['name'] == 'run_python']
            assert actions[0]['status'] == 'failed' and actions[0]['result']['code'] == 'CODE_KEY_ERROR'
            assert actions[-1]['status'] == 'completed'
            print('REVIEW real repair and stale approval rejected')
        assert done['status'] == 'completed'
        artifacts = done['state']['artifacts']
        assert len(artifacts) == 2 and {r['name'] for r in artifacts} == {'summary.xlsx', 'chart.png'}
        asyncio.run(execution.clean_attempts(queue))
        for row in artifacts:
            result = api.get('/api/v1/files/' + row['id'] + '/download')
            assert result.is_success and cc.sha(result.content) == row['sha256']
            if row['name'] == 'chart.png':
                assert result.content.startswith(b'\x89PNG\r\n\x1a\n')
            else:
                sheet = openpyxl.load_workbook(io.BytesIO(result.content)).active
                print(
                    'REVIEW shape',
                    sheet.max_column,
                    sheet.max_row,
                    'header',
                    sheet['A1'].value == 'total',
                    'sum',
                    sheet['A2'].value == 100,
                )
                assert sheet.max_column == 1 and sheet.max_row == 2
                assert sheet['A1'].value == 'total' and sheet['A2'].value == 100
        print('REVIEW verified two downloads and sum 100')
        from app.sandbox.db_check import check_database

        report = check_database()
        for name, passed in report['checks'].items():
            if not passed:
                print('REVIEW preflight failed', name)
        assert report['ok']
        print('REVIEW database grants RLS and consistency verified')
        with Session(owner) as db:
            scripts = list(db.scalars(select(CodeScript).order_by(CodeScript.version)))
            assert scripts and all(x.ciphertext for x in scripts)
            assert not db.scalar(select(SandboxWork.id).where(SandboxWork.kind.notin_(['done', 'sweep'])))
            assert not db.scalar(
                select(SandboxWork.id).where(SandboxWork.kind == 'sweep', SandboxWork.upload != 'verified')
            )
            for record in scripts:
                payload = check(api.get('/api/v1/' + url + '/code/scripts/' + str(record.version)))
                assert (
                    cc.sha(payload['source'].encode()) == record.sha256
                    and payload['source'] not in record.ciphertext
                )
                assert payload['source'] not in str(done)
            print('REVIEW encrypted scripts and settled receipts', len(scripts))
        refused = post(create_path, json={**body, 'client_request_id': str(uuid4()), 'code_mode': 'propose'})
        assert refused['status'] == 'waiting_tool'
        closed = post(
            'task-runs/' + refused['id'] + '/respond', json=dict(revision=refused['revision'], decision='deny')
        )
        assert closed['status'] == 'cancelled' and not asyncio.run(task_worker.process_one(queue))
        stale = post(create_path, json={**body, 'client_request_id': str(uuid4())})
        with Session(owner) as db, db.begin():
            db.get(CodePolicy, orgid).enabled = False
        assert 'sandbox_code' not in catalog()
        assert api.get('/api/v1/' + url + '/code/scripts/1').status_code == 403
        reply = api.post(
            '/api/v1/task-runs/' + stale['id'] + '/respond',
            json={
                'revision': stale['revision'],
                'decision': 'allow_code_task',
                'confirmation_digest': stale['state']['pending']['confirmation_digest'],
            },
        )
        assert reply.status_code == 409 and not asyncio.run(task_worker.process_one(queue))
        print('REVIEW denial and organization policy revocation verified')


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    if not __debug__:
        raise RuntimeError('assertions required')
    if sys.argv[1:] == ['--child']:
        child()
    elif sys.argv[1:] in (['--local-synthetic'], ['--regression']):
        main()
    else:
        raise SystemExit('Explicit opt-in required')
