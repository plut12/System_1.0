"""Protocol and arithmetic regressions, using local ledgers without Docker or business services."""
import io
import json
import sqlite3
import sys
import time
from decimal import Decimal, localcontext, Context
from fractions import Fraction
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.sandbox import contract as c
from app.sandbox.container_io import attached, read_frame
from app.sandbox.csv_program import calculate
from app.sandbox.runner import Engine, ExecutionPermit, Manifest


def test_exact_statistics_and_rounding():
    values = ['12345678901234567890123456789012345', '1e300', '1', '-1e300', '1e-300']
    rows = []
    for order in (values, list(reversed(values))):
        row = calculate(io.StringIO('a\n' + '\n'.join(order) + '\n'))
        assert c.validate_result(row) == 1
        rows.append(row)
    assert rows[0] == rows[1]
    rational = sum(Fraction(value) for value in values) / len(values)
    with localcontext(Context(prec=128)):
        reference = Decimal(rational.numerator) / Decimal(rational.denominator)
        cancelled = calculate(io.StringIO('x\n1e35\n1\n-1e35\n'))
        assert c.validate_result(cancelled) == 1
        assert Decimal(cancelled.decode().strip().split(',')[-1]) == Decimal(1) / 3
    assert Decimal(rows[0].decode().strip().split(',')[-1]) == reference
    one = calculate(io.StringIO('v\n' + values[0] + '\n'))
    assert one.decode().splitlines()[1].split(',')[-3:] == [values[0]] * 3
    with pytest.raises(ValueError, match='single'):
        c.validate_result(b'column,rows,missing,numeric,min,max,mean\n1,1,0,1,1,3,2\n')


@pytest.mark.parametrize('value', ['9'*129, '1e-301', '1e9999'])
def test_numeric_limits(value):
    with pytest.raises(ValueError):
        calculate(io.StringIO(f'v\n{value}\n'))


def test_frame_is_bounded_before_body_and_rejects_trailing_bytes():
    for frame in [(c.OUTPUT_LIMIT+1).to_bytes(4,'big'), b'\x00\x00\x00\x02x', b'\x00\x00\x00\x01xx']:
        with pytest.raises(ValueError):
            read_frame(io.BytesIO(frame), prepare=False)
    assert read_frame(io.BytesIO(b'\x00\x00\x00\x01x'), prepare=False) == b'x'
    with pytest.raises(ValueError):
        read_frame(io.BytesIO(b'x'), prepare=True)


def test_stdout_and_stderr_are_drained_with_separate_limits():
    script = ("import sys; sys.stdout.buffer.write(b'\\0\\0\\0\\1x'); sys.stdout.flush(); "
              "sys.stderr.buffer.write(b'q'*{size})")
    command = [sys.executable, '-I', '-B', '-c']
    assert attached(command + [script.format(size=c.STDERR_LIMIT)], None, lambda: None) == b'x'
    with pytest.raises(ValueError, match='stderr'):
        attached(command + [script.format(size=c.STDERR_LIMIT+1)], None, lambda: None)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    engine = Engine(tmp_path, 'sha256:'+'a'*64)
    engine.initialize_ledger()
    monkeypatch.setattr(engine, 'cleanup', lambda ident: True)
    monkeypatch.setattr(engine.pool, 'submit', lambda *args: None)
    yield engine
    engine.pool.shutdown()


def manifest(engine):
    return Manifest(**{key: uuid4() for key in ('run_id','action_id','owner_id','org_id')},
                    protocol=2, ledger_id=engine.ledger_id, approval_id=str(uuid4()),
                    generation=1, image=engine.image, input_size=1, input_sha256=c.sha(b'x'),
                    profile=c.digest(c.PROFILE), arguments_sha256='a'*64, authorization_sha256='b'*64,
                    delivery_sha256='c'*64, create_before=int(time.time())+55)


def permit(plan, seq):
    return ExecutionPermit(ledger_id=plan.ledger_id, generation=plan.generation, seq=seq,
                           manifest_sha256=c.digest(plan.model_dump(mode='json')), not_after=time.time()+8)


def test_close_before_create_is_durable_and_fences_delayed_requests(ledger):
    plan, ident = manifest(ledger), str(uuid4())
    with pytest.raises(HTTPException):
        ledger.cancel(ident, plan.model_copy(update={'ledger_id': uuid4()}))
    status = ledger.cancel(ident, plan)
    assert status['closed'] and status['cleaned'] and status['phase'] == 'stopped'
    assert status['manifest_sha256'] == c.digest(plan.model_dump(mode='json'))
    fresh = Engine(ledger.root, ledger.image)
    try:
        fresh.initialize_ledger()
        assert fresh.ledger_id == ledger.ledger_id
        with pytest.raises(HTTPException):
            fresh.create(ident, plan)
        with pytest.raises(HTTPException):
            fresh.start(ident, permit(plan, 1))
    finally:
        fresh.pool.shutdown()


def test_permits_bound_to_manifest_and_ledger_without_duplicate_extensions(ledger):
    plan, ident = manifest(ledger), str(uuid4())
    ledger.create(ident, plan)
    ledger.transfer(ident, b'x')
    first = permit(plan, 1)
    for change in ({'generation':2}, {'ledger_id':uuid4()}, {'manifest_sha256':'f'*64}, {'not_after':time.time()-1}):
        with pytest.raises(HTTPException):
            ledger.start(ident, first.model_copy(update=change))
    assert ledger.start(ident, first)['phase'] == 'running'
    original = ledger.running[ident]
    assert ledger.start(ident, first)['phase'] == 'running'
    assert ledger.running[ident] == original
    second = permit(plan, 2)
    ledger.renew(ident, second)
    extended = ledger.running[ident]
    ledger.renew(ident, second)
    assert ledger.running[ident] == extended
    with pytest.raises(HTTPException):
        ledger.renew(ident, first)
    with pytest.raises(HTTPException):
        ledger.cancel(ident)
    assert ledger.cancel(ident, plan)['phase'] == 'stopping'
    with pytest.raises(HTTPException):
        ledger.renew(ident, permit(plan, 3))


def test_expired_result_retains_identity_for_scoped_ack(ledger):
    plan, ident = manifest(ledger), str(uuid4())
    ledger.create(ident, plan)
    digest = c.sha(b'old result')
    plan_digest = c.digest(plan.model_dump(mode='json'))
    with ledger.connection() as db:
        db.execute("UPDATE attempts SET phase='sealed', result_state='sealed', output=?, result_size=?, "
                   "result_sha=?, cleaned=1, deadline=? WHERE id=?", (b'old result', 10, digest, time.time()-1, ident))
    status = ledger.status(ident)
    assert status['result_state'] == 'expired' and status['result'] == {'size': 10, 'sha256': digest}
    with pytest.raises(HTTPException):
        ledger.acknowledge(ident, digest, str(uuid4()), plan_digest)
    for _ in range(2):
        assert ledger.acknowledge(ident, digest, ledger.ledger_id, plan_digest)['acknowledged']


def test_legacy_ledger_migrates_expired_receipt_and_requires_v2_to_execute(tmp_path):
    ident = str(uuid4())
    original = {'generation': 1, 'action_id': str(uuid4())}
    output = b'already published'
    engine = Engine(tmp_path, 'sha256:'+'a'*64)
    try:
        with sqlite3.connect(engine.db) as conn:
            conn.execute('CREATE TABLE attempts (id TEXT PRIMARY KEY, manifest TEXT NOT NULL, phase TEXT NOT NULL, '
                         'deadline REAL NOT NULL, input BLOB, output BLOB, error TEXT, cleaned INTEGER NOT NULL DEFAULT 0)')
            conn.execute("INSERT INTO attempts(id,manifest,phase,deadline,output,cleaned) VALUES(?,?,'sealed',?,?,1)",
                         (ident, json.dumps(original), time.time()-1, output))
        engine.initialize_ledger()
        receipt = engine.status(ident)
        assert receipt['protocol'] == 1 and receipt['result_state'] == 'expired'
        assert receipt['result'] == {'size': len(output), 'sha256': c.sha(output)}
        token = permit(manifest(engine), 1).model_copy(update={'manifest_sha256': c.digest(original)})
        for execute in (engine.start, engine.renew):
            with pytest.raises(HTTPException, match='execution_permit_mismatch'):
                execute(ident, token)
        assert engine.acknowledge(ident, c.sha(output), None, None)['acknowledged']
    finally:
        engine.pool.shutdown()


def test_generation_cannot_overlap_or_go_backwards(ledger):
    plan = manifest(ledger)
    old, new = str(uuid4()), str(uuid4())
    next_plan = plan.model_copy(update={'generation': 2})
    ledger.create(old, plan)
    with pytest.raises(HTTPException):
        ledger.create(new, next_plan)
    ledger.cancel(old, plan)
    assert ledger.create(new, next_plan)['generation'] == 2
    with pytest.raises(HTTPException):
        ledger.create(str(uuid4()), plan)


def test_profile_checks_tmpfs_and_program_before_start(ledger, monkeypatch):
    ident, volume = str(uuid4()), 'private-input'
    ledger.running[ident] = (time.monotonic()+10, time.monotonic()+30)
    argv = [*c.PROFILE['argv'], c.PROGRAM.decode()]
    labels = {'io.haigong.sandbox.ledger': ledger.ledger_id, 'io.haigong.sandbox.attempt': ident}
    spec = {'Image': ledger.image, 'Path': c.PROFILE['python'], 'Args': argv,
            'Config': {'User': '65534:65534', 'Entrypoint': [c.PROFILE['python']], 'Cmd': argv,
                       'OpenStdin': False, 'Tty': False, 'Labels': labels},
            'HostConfig': {'NetworkMode': 'none', 'ReadonlyRootfs': True, 'Privileged': False,
                           'CapDrop':['ALL'], 'SecurityOpt':['no-new-privileges=true'], 'PidsLimit':32,
                           'Memory':c.PROFILE['memory'], 'MemorySwap':c.PROFILE['memory_swap'],
                           'NanoCpus':c.PROFILE['nano_cpus'], 'LogConfig':{'Type':'none'},
                           'Mounts':[{'VolumeOptions':{'NoCopy':True}}], 'Tmpfs':dict(c.PROFILE['tmpfs'])},
            'Mounts':[{'Type':'volume','Name':volume,'Destination':'/input','RW':False}]}
    monkeypatch.setattr(ledger, 'docker', lambda *args: None)
    monkeypatch.setattr(ledger, 'inspect', lambda *args: spec)
    ledger.isolated(ident, 'compute', volume)
    spec['Config']['Cmd'] = []
    with pytest.raises(RuntimeError, match='profile'):
        ledger.isolated(ident, 'compute', volume)
    spec['Config']['Cmd'] = argv
    spec['HostConfig']['Tmpfs']['/work'] = 'rw,nosuid,nodev,size=16m'
    with pytest.raises(RuntimeError, match='tmpfs'):
        ledger.isolated(ident, 'compute', volume)


def test_idle_clock_handles_gradual_vm_corrections(ledger, monkeypatch):
    wall, mono = ledger.clock_anchor
    for tick in range(1, 121):
        monkeypatch.setattr(time, 'time', lambda: wall + tick * 30.02)
        monkeypatch.setattr(time, 'monotonic', lambda: mono + tick * 30)
        with ledger.connection() as db:
            ledger.refresh_idle_clock(db)
        assert ledger.verified_clock() == time.time()
    assert ledger.clock_anchor == (time.time(), time.monotonic())


def test_open_attempt_keeps_original_clock_anchor(ledger):
    plan, ident = manifest(ledger), str(uuid4())
    ledger.create(ident, plan)
    anchor = ledger.clock_anchor
    with ledger.connection() as db:
        ledger.refresh_idle_clock(db)
    assert ledger.clock_anchor == anchor


def test_clock_step_rejects_new_execution_but_allows_closure(ledger, monkeypatch):
    plan, ident = manifest(ledger), str(uuid4())
    monkeypatch.setattr(ledger, 'clock_anchor', (time.time()-20, time.monotonic()))
    with ledger.connection() as db:
        ledger.refresh_idle_clock(db)
    with pytest.raises(HTTPException, match='clock_uncertain'):
        ledger.create(ident, plan)
    assert ledger.cancel(ident, plan)['cleaned']
