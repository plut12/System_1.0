"""Private, durable Runner for a single reviewed CSV program per container."""
import asyncio
import csv
import hmac
import json
import os
import sqlite3
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.sandbox import contract as c

PREPARE = """import hashlib,os,signal,sys
signal.alarm(30)
size=int(sys.argv[1]); data=sys.stdin.buffer.read(size+1)
if len(data)!=size or hashlib.sha256(data).hexdigest()!=sys.argv[2]: raise SystemExit(2)
with open('/input/source.csv','xb') as out: out.write(data)
os.chmod('/input/source.csv',0o444)
"""
TERMINAL = {'sealed', 'failed', 'stopped', 'acknowledged'}


class Manifest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    org_id: UUID
    owner_id: UUID
    run_id: UUID
    action_id: UUID
    generation: int = Field(ge=1)
    input_sha256: str = Field(pattern=c.SHA)
    input_size: int = Field(gt=0, le=c.INPUT_LIMIT)
    image: str = Field(pattern=c.IMAGE)
    profile: str = Field(pattern=c.SHA)
    arguments_sha256: str = Field(pattern=c.SHA)
    authorization_sha256: str = Field(pattern=c.SHA)
    delivery_sha256: str = Field(pattern=c.SHA)


class Engine:
    def __init__(self, root: Path, image: str):
        if not c.IMAGE.fullmatch(image):
            raise ValueError('Runner image must be pinned by ID')
        root.mkdir(parents=True, exist_ok=True)
        self.root, self.image = root.resolve(), image
        self.db = self.root / 'attempts.sqlite'
        self.prefix = 'hgcsv-' + c.sha(str(self.root).encode())[:12]
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.running: dict[str, tuple[float, float]] = {}

    @contextmanager
    def connection(self):
        with self.lock:
            db = sqlite3.connect(self.db, timeout=3)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    yield db
            finally:
                db.close()

    def initialize(self):
        self.docker('image', 'inspect', self.image, timeout=12)
        security = json.loads(self.docker('info', '--format', '{{json .SecurityOptions}}', timeout=12).stdout)
        if not any('name=seccomp' in option and 'unconfined' not in option for option in security or []):
            raise RuntimeError('Docker must enforce its default seccomp profile')
        with self.connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, manifest TEXT NOT NULL, phase TEXT NOT NULL, '
                       'deadline REAL NOT NULL, input BLOB, output BLOB, error TEXT, cleaned INTEGER NOT NULL DEFAULT 0)')
            rows = db.execute("SELECT id FROM attempts WHERE phase IN ('running','stopping','unknown')").fetchall()
        for row in rows:
            self.cancel(row['id'])

    def docker(self, *args, timeout=4, data=None, check=True):
        return subprocess.run(['docker', *args], timeout=timeout, input=data, capture_output=True, check=check)

    def names(self, ident):
        prefix = self.prefix + '-' + ident
        return prefix + '-in', prefix + '-prep', prefix + '-job'

    def cleanup(self, ident):
        volume, prep, compute = self.names(ident)
        try:
            operations = [('rm', '-f', compute), ('rm', '-f', prep), ('volume', 'rm', volume)]
            results = [self.docker(*args, check=False) for args in operations]
        except (OSError, subprocess.TimeoutExpired):
            return False
        return all(item.returncode == 0 or b'no such' in item.stderr.lower() for item in results)

    def prune(self, db):
        now = time.time()
        db.execute("UPDATE attempts SET output=NULL, phase='acknowledged' WHERE phase='sealed' AND deadline < ?", (now,))
        db.execute("UPDATE attempts SET input=NULL, phase='stopped', cleaned=1 WHERE phase IN ('created','input_ready') AND deadline < ?", (now,))
        db.execute("DELETE FROM attempts WHERE phase IN ('acknowledged','stopped','failed') AND cleaned=1 AND deadline < ?", (now - 86400,))

    def row(self, db, ident):
        self.prune(db)
        row = db.execute('SELECT * FROM attempts WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise HTTPException(404, 'attempt_not_found')
        return row

    def status(self, ident):
        with self.connection() as db:
            row = self.row(db, ident)
            result = row['output']
            return {'phase': row['phase'], 'error': row['error'], 'cleaned': bool(row['cleaned']),
                    'manifest_sha256': c.digest(json.loads(row['manifest'])),
                    'result': {'size': len(result), 'sha256': c.sha(result)} if result is not None else None}

    def create(self, ident, manifest):
        if manifest.image != self.image or manifest.profile != c.digest(c.PROFILE):
            raise HTTPException(409, 'runner_profile_mismatch')
        payload = manifest.model_dump_json()
        with self.connection() as db:
            prior = db.execute('SELECT manifest FROM attempts WHERE id=?', (ident,)).fetchone()
            if prior and json.loads(prior['manifest']) != json.loads(payload):
                raise HTTPException(409, 'attempt_manifest_changed')
            self.prune(db)
            active = db.execute("SELECT count(*) FROM attempts WHERE phase IN ('created','input_ready','running','sealed','unknown','stopping')").fetchone()[0]
            if not prior and active >= 12:
                raise HTTPException(429, 'runner_capacity')
            db.execute('INSERT OR IGNORE INTO attempts (id, manifest, phase, deadline) VALUES (?,?,?,?)',
                       (ident, payload, 'created', time.time() + 60))
        return self.status(ident)

    def transfer(self, ident, raw):
        with self.connection() as db:
            row = self.row(db, ident)
            manifest = json.loads(row['manifest'])
            if len(raw) != manifest['input_size'] or c.sha(raw) != manifest['input_sha256']:
                raise HTTPException(422, 'input_digest_mismatch')
            if row['phase'] == 'created':
                db.execute("UPDATE attempts SET input=?, phase='input_ready' WHERE id=?", (raw, ident))
        return self.status(ident)

    def start(self, ident):
        with self.connection() as db:
            row = self.row(db, ident)
            if row['phase'] == 'created':
                raise HTTPException(409, 'input_not_ready')
            if row['phase'] == 'input_ready':
                if len(self.running) >= 2:
                    raise HTTPException(429, 'runner_capacity')
                now = time.monotonic()
                self.running[ident] = (now + c.LEASE_SECONDS, now + c.HARD_SECONDS)
                db.execute("UPDATE attempts SET phase='running' WHERE id=?", (ident,))
                # _run waits on this same lock until the state transition has committed.
                self.pool.submit(self.run, ident)
        return self.status(ident)

    def renew(self, ident):
        with self.lock:
            if ident in self.running:
                lease, hard = self.running[ident]
                if time.monotonic() < min(lease, hard):
                    self.running[ident] = (min(time.monotonic() + c.LEASE_SECONDS, hard), hard)
        return self.status(ident)

    def cancel(self, ident):
        with self.connection() as db:
            row = self.row(db, ident)
            if ident in self.running:
                self.running[ident] = (0, 0)
                db.execute("UPDATE attempts SET phase='stopping' WHERE id=?", (ident,))
                return {'phase': 'stopping', 'cleaned': False}
            if row['phase'] == 'acknowledged' or row['phase'] == 'stopped' and row['cleaned']:
                return {'phase': row['phase'], 'cleaned': bool(row['cleaned'])}
            db.execute("UPDATE attempts SET phase='stopping', output=NULL, input=NULL WHERE id=?", (ident,))
        cleaned = self.cleanup(ident)
        with self.connection() as db:
            db.execute('UPDATE attempts SET phase=?, cleaned=? WHERE id=?', ('stopped' if cleaned else 'unknown', cleaned, ident))
        return self.status(ident)

    def permitted(self, ident):
        with self.lock:
            lease, hard = self.running[ident]
            if time.monotonic() >= min(lease, hard):
                raise TimeoutError('runner lease or hard deadline expired')

    def isolated(self, ident, name, volume, *, prepare=None):
        self.permitted(ident)
        user = '0:0' if prepare else '65534:65534'
        mount = f'type=volume,source={volume},target=/input,volume-nocopy' + ('' if prepare else ',readonly')
        program = PREPARE if prepare else c.PROGRAM.decode()
        self.docker('create', '--name', name, '--label', f'io.haigong.sandbox.attempt={ident}',
            '--pull=never', '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges:true',
            '--user', user, '--memory=256m', '--memory-swap=256m', '--cpus=0.5', '--pids-limit=32',
            '--log-driver=none', '--tmpfs', '/work:rw,noexec,nosuid,nodev,size=16m', '--mount', mount,
            '--entrypoint=/usr/local/bin/python', *(['--interactive'] if prepare else []), self.image,
            '-I', '-B', '-c', program, *(prepare or []))
        spec = json.loads(self.docker('inspect', name).stdout)[0]
        host = spec['HostConfig']
        mounts = spec['Mounts']
        if (spec['Image'] != self.image or spec['Config']['User'] != user or host['NetworkMode'] != 'none'
                or not host['ReadonlyRootfs'] or host['Privileged'] or host.get('Binds') or host.get('CapAdd')
                or host.get('CapDrop') != ['ALL'] or host.get('SecurityOpt') != ['no-new-privileges:true']
                or host['PidsLimit'] != c.PROFILE['pids'] or host['Memory'] != c.PROFILE['memory']
                or host['MemorySwap'] != c.PROFILE['memory'] or host['NanoCpus'] != c.PROFILE['nano_cpus']
                or host['LogConfig']['Type'] != 'none' or len(mounts) != 1 or mounts[0]['Type'] != 'volume'
                or mounts[0]['Name'] != volume or mounts[0]['Destination'] != '/input' or mounts[0]['RW'] != bool(prepare)):
            raise RuntimeError('isolation profile mismatch')

    def process(self, ident, name, data=None):
        self.permitted(ident)
        args = ['docker', 'start', '-a', *(['-i'] if data is not None else []), name]
        with subprocess.Popen(args, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                while True:
                    self.permitted(ident)
                    try:
                        output, _ = process.communicate(data, timeout=.25)
                        break
                    except subprocess.TimeoutExpired:
                        data = None
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
            if process.returncode:
                raise ValueError('container failed')
            return output

    def run(self, ident):
        phase, error, output = 'failed', None, None
        volume, prep, compute = self.names(ident)
        try:
            with self.connection() as db:
                row = self.row(db, ident)
                metadata, data = json.loads(row['manifest']), row['input']
            self.permitted(ident)
            self.docker('volume', 'create', '--label', f'io.haigong.sandbox.attempt={ident}', volume)
            self.isolated(ident, prep, volume, prepare=[str(metadata['input_size']), metadata['input_sha256']])
            self.process(ident, prep, data)
            self.isolated(ident, compute, volume)
            frame = self.process(ident, compute)
            if len(frame) < 4 or int.from_bytes(frame[:4], 'big') != len(frame) - 4:
                raise ValueError('invalid output frame')
            c.validate_result(frame[4:])
            self.permitted(ident)
            phase, output = 'sealed', frame[4:]
        except TimeoutError:
            error = 'SANDBOX_DEADLINE'
        except (ValueError, csv.Error):
            error = 'SANDBOX_INVALID_RESULT'
        except (OSError, subprocess.SubprocessError, RuntimeError):
            error = 'SANDBOX_ISOLATION_UNAVAILABLE'
        finally:
            cleaned = self.cleanup(ident)
            with self.connection() as db:
                if self.running.pop(ident, None) == (0, 0):
                    phase, output = 'stopped', None
                if not cleaned:
                    phase, error, output = 'unknown', 'SANDBOX_OUTCOME_UNKNOWN', None
                db.execute('UPDATE attempts SET phase=?, input=NULL, output=?, error=?, cleaned=?, deadline=? WHERE id=?',
                           (phase, output, error, cleaned, time.time() + c.RESULT_TTL, ident))


def create_app(engine, token):
    if len(token) < 32:
        raise ValueError('Runner requires a private service token with at least 32 characters')

    @asynccontextmanager
    async def lifespan(app):
        engine.initialize()
        async def maintain():
            while True:
                await asyncio.sleep(30)
                with engine.connection() as db:
                    engine.prune(db)
                    unknown = db.execute("SELECT id FROM attempts WHERE phase='unknown' LIMIT 12").fetchall()
                for row in unknown:
                    await asyncio.to_thread(engine.cancel, row['id'])

        maintenance = asyncio.create_task(maintain())
        try:
            yield
        finally:
            maintenance.cancel()
            await asyncio.gather(maintenance, return_exceptions=True)
            with engine.lock:
                for ident in engine.running:
                    engine.running[ident] = (0, 0)
            engine.pool.shutdown(wait=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware('http')
    async def authenticated(request, call_next):
        if not hmac.compare_digest(request.headers.get('authorization', '').encode(), ('Bearer ' + token).encode()):
            return Response(status_code=401)
        return await call_next(request)

    @app.get('/health')
    def health():
        return {'image': engine.image, 'profile': c.digest(c.PROFILE)}

    @app.put('/attempts/{ident}')
    def create(ident: UUID, manifest: Manifest):
        return engine.create(str(ident), manifest)

    @app.put('/attempts/{ident}/input')
    async def upload(ident: UUID, request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > c.INPUT_LIMIT:
                raise HTTPException(413, 'input_too_large')
            raw.extend(chunk)
        return engine.transfer(str(ident), bytes(raw))

    @app.post('/attempts/{ident}/start')
    def start(ident: UUID):
        return engine.start(str(ident))

    @app.post('/attempts/{ident}/renew')
    def renew(ident: UUID):
        return engine.renew(str(ident))

    @app.post('/attempts/{ident}/cancel')
    def cancel(ident: UUID):
        return engine.cancel(str(ident))

    @app.get('/attempts/{ident}')
    def status(ident: UUID):
        return engine.status(str(ident))

    @app.get('/attempts/{ident}/result')
    def result(ident: UUID):
        with engine.connection() as db:
            row = engine.row(db, str(ident))
            if row['phase'] != 'sealed' or not row['cleaned']:
                raise HTTPException(409, 'result_not_available')
            return Response(row['output'], media_type='text/csv', headers={'X-Result-SHA256': c.sha(row['output'])})

    @app.post('/attempts/{ident}/ack')
    def ack(ident: UUID, digest: str = Header(alias='X-Result-SHA256')):
        with engine.connection() as db:
            row = engine.row(db, str(ident))
            if row['phase'] == 'acknowledged':
                if row['error'] != digest:
                    raise HTTPException(409, 'result_digest_mismatch')
            elif row['phase'] != 'sealed' or c.sha(row['output']) != digest:
                raise HTTPException(409, 'result_digest_mismatch')
            else:
                db.execute("UPDATE attempts SET phase='acknowledged', output=NULL, error=? WHERE id=?", (digest, str(ident)))
        return {'acknowledged': True}

    return app


def main():
    import ssl
    import uvicorn

    host = os.environ.get('SANDBOX_BIND_HOST', '127.0.0.1')
    tls = {name: os.environ.get(var) for name, var in [('ssl_keyfile', 'SANDBOX_TLS_KEY'),
        ('ssl_certfile', 'SANDBOX_TLS_CERT'), ('ssl_ca_certs', 'SANDBOX_TLS_CA')]}
    if host != '127.0.0.1' and not all(tls.values()):
        raise ValueError('External Runner binding requires mutually authenticated TLS')
    root = Path(os.environ['SANDBOX_RUNNER_STATE'])
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'runner.lock').open('a+b') as process_lock:
        if os.name == 'nt':
            import msvcrt
            process_lock.seek(0)
            msvcrt.locking(process_lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(process_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        engine = Engine(root, os.environ['SANDBOX_RUNNER_IMAGE'])
        uvicorn.run(create_app(engine, os.environ['SANDBOX_RUNNER_TOKEN']), host=host,
                    port=int(os.environ.get('SANDBOX_BIND_PORT', '18185')), access_log=False,
                    ssl_cert_reqs=ssl.CERT_REQUIRED if all(tls.values()) else ssl.CERT_NONE, **tls)


if __name__ == '__main__':
    main()
