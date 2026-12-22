"""Private v3 code Runner. The v2 ledger and endpoints are never opened by this service."""
import asyncio
import hmac
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError

from app.sandbox import code_contract as c, code_io as io, runner as base
from app.sandbox.code_contract import ExecutionPermit, Manifest
from app.sandbox.code_isolation import Isolation


def desktop_pin(production, env):
    """Only an explicitly enrolled local Desktop installation may select runc."""
    pin = env.get('SANDBOX_CODE_DESKTOP_ENGINE', '')
    environment = env.get('ENVIRONMENT', '')
    if not pin and environment.strip().lower() != 'desktop':
        return ''
    if (production is not True or environment != 'desktop' or env.get('SANDBOX_PRODUCTION') != 'true'
            or not pin or len(pin) > 128 or not pin.isascii() or not pin.isprintable() or ' ' in pin):
        raise RuntimeError('Desktop mode requires an explicit local engine and production controls')
    return pin


class Engine(Isolation, base.Engine):
    def __init__(self, root, image, *, production=False, desktop=False):
        self.desktop_pin = desktop_pin(production, os.environ) if desktop else ''
        if desktop and not self.desktop_pin:
            raise RuntimeError('Desktop mode requires explicit enrollment')
        super().__init__(Path(root), image, production=production)
        self.prefix = 'hgcode-' + c.sha(str(self.root).encode())[:12]
        self.db = self.root / 'code-attempts.sqlite'

    def initialize(self):
        if not self.production:
            self.daemon_id = self.verify_node()
        super().initialize()

    def initialize_ledger(self):
        existing = self.db.is_file() and self.db.stat().st_size > 0
        super().initialize_ledger()
        with self.connection() as db:
            if db.execute("SELECT 1 FROM attempts WHERE json_extract(manifest,'$.protocol') IS NOT 3 OR "
                          "json_extract(manifest,'$.ledger_id') IS NOT ? LIMIT 1", (self.ledger_id,)).fetchone():
                raise RuntimeError('wrong code ledger')
            db.execute('CREATE TABLE IF NOT EXISTS code_mode (id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL)')
            mode = 'desktop' if self.desktop else 'production' if self.production else 'synthetic'
            prior = db.execute('SELECT mode FROM code_mode WHERE id=1').fetchone()
            if prior is None:
                if self.desktop and existing:
                    raise RuntimeError('Desktop mode requires a separate ledger')
                db.execute('INSERT INTO code_mode VALUES(1,?)', (mode,))
            elif prior['mode'] != mode:
                raise RuntimeError('code ledger execution mode changed')
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS code_generation ON attempts("
                       "json_extract(manifest,'$.org_id'),json_extract(manifest,'$.action_id'),"
                       "json_extract(manifest,'$.generation'))")
            db.execute('CREATE TABLE IF NOT EXISTS code_data (attempt TEXT, slot TEXT, data BLOB NOT NULL, '
                       'output INTEGER NOT NULL, PRIMARY KEY(attempt,slot,output))')
            db.execute('CREATE TABLE IF NOT EXISTS code_receipts (attempt TEXT PRIMARY KEY, result TEXT, error_line INTEGER)')
            db.execute("CREATE TRIGGER IF NOT EXISTS release_data AFTER UPDATE ON attempts BEGIN "
                       "DELETE FROM code_data WHERE attempt=NEW.id AND ((output=0 AND NEW.phase NOT IN "
                       "('created','input_ready','running')) OR (output=1 AND NEW.result_state!='sealed')); END")
            db.execute("CREATE TRIGGER IF NOT EXISTS release_receipt AFTER DELETE ON attempts BEGIN "
                       "DELETE FROM code_receipts WHERE attempt=OLD.id; DELETE FROM code_data WHERE attempt=OLD.id; END")

    def prune(self, db):
        super().prune(db)
        db.execute("UPDATE attempts SET closed_at=? WHERE result_state='expired' AND closed_at IS NULL", (time.time(),))

    def readiness(self):
        status = super().readiness()
        status.update(protocol=c.PROTOCOL, runtime=self.runtime, production=self.production, desktop=self.desktop)
        if status['ready'] and status['capacity']['state_free_bytes'] < base.STATE_RESERVE + 2 * c.INPUT_LIMIT:
            status.update(reason='capacity', ready=False)
        return status

    def status(self, ident):
        with self.lock:
            status = super().status(ident)
            with self.connection() as db:
                row = db.execute('SELECT result,error_line FROM code_receipts WHERE attempt=?', (ident,)).fetchone()
            status['result'] = json.loads(row['result']) if row and row['result'] else None
            status['error_line'] = row['error_line'] if row else None
            return status

    def create(self, ident, manifest):
        self.ensure_ledger(manifest)
        if (str(manifest.attempt_id) != ident or manifest.image != self.image
                or manifest.profile != c.digest(c.PROFILE)):
            raise HTTPException(409, 'runner_profile_mismatch')
        payload = manifest.model_dump(mode='json')
        self.require_node()
        with self.connection() as db:
            now = self.verified_clock()
            self.prune(db)
            prior = db.execute('SELECT manifest,closed_at FROM attempts WHERE id=?', (ident,)).fetchone()
            if prior and json.loads(prior['manifest']) != payload:
                raise HTTPException(409, 'attempt_manifest_changed')
            if (prior and prior['closed_at'] is not None) or manifest.create_before <= now:
                raise HTTPException(409, 'attempt_closed_or_expired')
            if not prior:
                if manifest.create_before > now + c.CREATE_WINDOW + 2:
                    raise HTTPException(409, 'creation_window_too_long')
                older = db.execute("SELECT closed_at,cleaned,json_extract(manifest,'$.generation') AS generation "
                                   "FROM attempts WHERE json_extract(manifest,'$.org_id')=? AND "
                                   "json_extract(manifest,'$.action_id')=? ORDER BY generation DESC LIMIT 1",
                                   (str(manifest.org_id), str(manifest.action_id))).fetchone()
                if older and (older['generation'] >= manifest.generation or older['closed_at'] is None or not older['cleaned']):
                    raise HTTPException(409, 'action_generation_not_closed')
                active = db.execute("SELECT count(*),coalesce(sum(json_extract(manifest,'$.org_id')=?),0),"
                                    "coalesce(sum(json_extract(manifest,'$.run_id')=? AND phase IN "
                                    "('created','input_ready','running','stopping','unknown')),0) "
                                    "FROM attempts WHERE phase IN ('created','input_ready','running','stopping','unknown') "
                                    "OR result_state='sealed'", (str(manifest.org_id), str(manifest.run_id))).fetchone()
                reserve = base.STATE_RESERVE + (active[0] + 1) * (c.INPUT_LIMIT + c.OUTPUT_LIMIT + c.SCRIPT_LIMIT)
                if active[0] >= base.MAX_ACTIVE or active[1] >= 8 or active[2] or shutil.disk_usage(self.root).free < reserve:
                    raise HTTPException(429, 'runner_capacity')
                try:
                    db.execute('INSERT INTO attempts(id,manifest,phase,deadline) VALUES(?,?,?,?)',
                               (ident, json.dumps(payload), 'created', min(manifest.create_before, now + c.CREATE_WINDOW)))
                except sqlite3.IntegrityError:
                    raise HTTPException(409, 'generation_already_registered') from None
        return self.status(ident)

    def slot(self, db, ident, name):
        row = self.row(db, ident)
        if row['phase'] not in ('created', 'input_ready') or row['closed_at'] is not None:
            raise HTTPException(409, 'input_closed')
        descriptor = next((b for b in json.loads(row['manifest'])['blobs'] if b['slot'] == name), None)
        if not descriptor:
            raise HTTPException(404, 'unknown_input_slot')
        return descriptor

    def transfer(self, ident, name, raw):
        with self.connection() as db:
            descriptor = self.slot(db, ident, name)
            if len(raw) != descriptor['size'] or c.sha(raw) != descriptor['sha256']:
                raise HTTPException(422, 'input_digest_mismatch')
            db.execute('INSERT OR IGNORE INTO code_data VALUES(?,?,?,0)', (ident, name, raw))
            db.execute("UPDATE attempts SET phase='input_ready' WHERE id=? AND json_array_length(manifest,'$.blobs')="
                       "(SELECT count(*) FROM code_data WHERE attempt=? AND output=0)", (ident, ident))
        return self.status(ident)

    def validate_permit(self, row, permit):
        manifest = json.loads(row['manifest'])
        if (manifest.get('protocol') != 3 or str(permit.ledger_id) != self.ledger_id
                or manifest['generation'] != permit.generation or c.digest(manifest) != permit.manifest_sha256):
            raise HTTPException(409, 'execution_permit_mismatch')
        remaining = permit.not_after - self.verified_clock()
        if not math.isfinite(remaining) or remaining <= c.CLOCK_MARGIN or remaining > c.LEASE_SECONDS + 1:
            raise HTTPException(409, 'execution_permit_expired')
        return time.monotonic() + min(c.LEASE_SECONDS, remaining - c.CLOCK_MARGIN)

    def start(self, ident, permit):
        self.require_node()
        with self.lock:
            with self.connection() as db:
                row = self.row(db, ident)
                end = self.validate_permit(row, permit)
                if row['closed_at'] is not None or row['phase'] in ('stopped', 'stopping', 'unknown'):
                    raise HTTPException(409, 'attempt_closed')
                dispatch = row['phase'] == 'input_ready'
                if row['phase'] == 'created':
                    raise HTTPException(409, 'input_not_ready')
                if dispatch:
                    if len(self.running) >= base.MAX_RUNNING:
                        raise HTTPException(429, 'runner_capacity')
                    db.execute("UPDATE attempts SET phase='running',last_seq=?,last_permit=? WHERE id=?",
                               (permit.seq, c.digest(permit.model_dump(mode='json')), ident))
            if dispatch:
                self.running[ident] = (end, time.monotonic() + c.HARD_SECONDS)
                try:
                    self.pool.submit(self.run, ident)
                except RuntimeError:
                    self.running.pop(ident, None)
                    with self.connection() as db:
                        db.execute("UPDATE attempts SET phase='failed',closed_at=?,cleaned=1,"
                                   "error='SANDBOX_ISOLATION_UNAVAILABLE' WHERE id=?", (time.time(), ident))
                    raise HTTPException(503, 'runner_unavailable') from None
        return self.status(ident)

    def cancel(self, ident, manifest=None, *, recovery=False, **kwargs):
        if (not manifest and not recovery) or (manifest and str(manifest.attempt_id) != ident):
            raise HTTPException(409, 'manifest_required')
        return super().cancel(ident, manifest, recovery=recovery, **kwargs)

    def run(self, ident):
        phase, error, line, result, contents = 'failed', None, None, None, []
        try:
            with self.connection() as db:
                manifest = json.loads(self.row(db, ident)['manifest'])
                data = dict(db.execute('SELECT slot,data FROM code_data WHERE attempt=? AND output=0', (ident,)))
            result, contents = self.execute(ident, manifest, [data[b['slot']] for b in manifest['blobs']])
            phase = 'sealed'
        except io.TaskFailure as exc:
            error, line = exc.code, exc.line
        except TimeoutError:
            error = 'SANDBOX_DEADLINE'
        except (ValueError, RuntimeError, OSError, TypeError, KeyError, sqlite3.Error, subprocess.SubprocessError):
            error = 'SANDBOX_ISOLATION_UNAVAILABLE'
        finally:
            try:
                cleaned = self.cleanup(ident)
            except Exception:
                cleaned = False
            with self.connection() as db:
                deadline = self.running.pop(ident, (0, 0))
                if deadline == (0, 0):
                    phase = 'stopped'
                elif phase == 'sealed' and time.monotonic() >= min(deadline):
                    phase, error = 'failed', 'SANDBOX_DEADLINE'
                if not cleaned:
                    phase, error = 'unknown', 'SANDBOX_OUTCOME_UNKNOWN'
                if phase != 'sealed':
                    result = None
                now = time.time()
                if result:
                    for entry, raw in zip(result['files'], contents, strict=True):
                        db.execute('INSERT INTO code_data VALUES(?,?,?,1)', (ident, entry['slot'], raw))
                db.execute('INSERT INTO code_receipts VALUES(?,?,?)', (ident, json.dumps(result) if result else None, line))
                db.execute("UPDATE attempts SET phase=?,error=?,cleaned=?,deadline=?,profile_verified=?,"
                           "result_state=?,result_sha=?,result_size=?,closed_at=? WHERE id=?",
                           (phase, error, cleaned, now + c.RESULT_TTL, bool(result),
                            'sealed' if result else 'none', result['sha256'] if result else None,
                            sum(map(len, contents)) if result else 0, None if result or not cleaned else now, ident))

    def result(self, ident, name):
        with self.connection() as db:
            row = self.row(db, ident)
            if row['phase'] != 'sealed' or row['result_state'] != 'sealed' or not row['cleaned']:
                raise HTTPException(409, 'result_not_available')
            item = db.execute('SELECT data FROM code_data WHERE attempt=? AND output=1 AND slot=?', (ident, name)).fetchone()
            if not item:
                raise HTTPException(404, 'unknown_output_slot')
            return Response(item[0], media_type='application/octet-stream', headers={
                'X-Result-SHA256': c.sha(item[0]), 'X-Ledger-Id': self.ledger_id,
                'X-Manifest-SHA256': c.digest(json.loads(row['manifest'])), 'Cache-Control': 'no-store'})


def create_app(engine, token):
    if len(token) < 32:
        raise ValueError('private service token required')

    @asynccontextmanager
    async def lifespan(app):
        engine.initialize()

        async def maintain():
            while True:
                await asyncio.sleep(30)
                with engine.connection() as db:
                    engine.refresh_idle_clock(db)
                    engine.prune(db)
                    unknown = db.execute("SELECT id FROM attempts WHERE phase='unknown' LIMIT 12").fetchall()
                for row in unknown:
                    await asyncio.to_thread(engine.cancel, row['id'], recovery=True)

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

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return Response(status_code=422)

    @app.middleware('http')
    async def authenticate(request, call_next):
        if engine.production and request.scope['scheme'] != 'https':
            return Response(status_code=403)
        if not hmac.compare_digest(request.headers.get('authorization', '').encode(), ('Bearer ' + token).encode()):
            return Response(status_code=401)
        if request.method in ('PUT', 'POST') and '/blobs/' not in request.url.path:
            size = request.headers.get('content-length', '0')
            if 'transfer-encoding' in request.headers or not size.isdigit() or len(size) > 6 or int(size) > c.METADATA_LIMIT:
                return Response(status_code=413)
        return await call_next(request)

    @app.get('/v3/health')
    def health():
        return {'protocol': c.PROTOCOL, 'ledger_id': engine.ledger_id, 'production': engine.production,
                'runtime': engine.runtime, 'desktop': engine.desktop, 'image': engine.image, 'profile': c.digest(c.PROFILE),
                'server_time': time.time(), 'clock_margin_seconds': c.CLOCK_MARGIN}

    @app.get('/v3/ready')
    def ready(response: Response):
        status = engine.readiness()
        response.status_code = 200 if status['ready'] else 503
        response.headers['Cache-Control'] = 'no-store'
        return status

    @app.put('/v3/attempts/{ident}')
    def create(ident: UUID, manifest: Manifest):
        return engine.create(str(ident), manifest)

    @app.get('/v3/attempts/{ident}')
    def status(ident: UUID):
        return engine.status(str(ident))

    @app.put('/v3/attempts/{ident}/blobs/{slot}')
    async def upload(ident: UUID, slot: str, request: Request):
        if not engine.upload_slots.acquire(blocking=False):
            raise HTTPException(429, 'upload_capacity')
        try:
            with engine.connection() as db:
                limit = engine.slot(db, str(ident), slot)['size']
            raw = bytearray()
            async with asyncio.timeout(c.CREATE_WINDOW):
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > limit:
                        raise HTTPException(413, 'input_too_large')
                    raw.extend(chunk)
            return await asyncio.to_thread(engine.transfer, str(ident), slot, bytes(raw))
        except TimeoutError:
            raise HTTPException(408, 'upload_timeout') from None
        finally:
            engine.upload_slots.release()

    @app.post('/v3/attempts/{ident}/start')
    def start(ident: UUID, permit: ExecutionPermit):
        return engine.start(str(ident), permit)

    @app.post('/v3/attempts/{ident}/renew')
    def renew(ident: UUID, permit: ExecutionPermit):
        return engine.renew(str(ident), permit)

    @app.post('/v3/attempts/{ident}/cancel')
    def cancel(ident: UUID, manifest: Manifest):
        return engine.cancel(str(ident), manifest)

    @app.get('/v3/attempts/{ident}/results/{slot}')
    def result(ident: UUID, slot: str):
        return engine.result(str(ident), slot)

    @app.post('/v3/attempts/{ident}/ack')
    def ack(ident: UUID, digest: str = Header(alias='X-Result-SHA256'),
            ledger: str = Header(alias='X-Ledger-Id'),
            manifest_sha: str = Header(alias='X-Manifest-SHA256')):
        return engine.acknowledge(str(ident), digest, ledger, manifest_sha)

    return app


def main():
    import ssl
    import uvicorn
    from app.sandbox.credentials import is_production, require_private_file, runner_token

    production = is_production()
    desktop = bool(desktop_pin(production, os.environ))
    host = os.environ.get('SANDBOX_BIND_HOST', '127.0.0.1')
    tls = {name: os.environ.get(var) for name, var in [('ssl_keyfile', 'SANDBOX_TLS_KEY'),
           ('ssl_certfile', 'SANDBOX_TLS_CERT'), ('ssl_ca_certs', 'SANDBOX_TLS_CA')]}
    if not production and host not in ('127.0.0.1', '::1'):
        raise RuntimeError('synthetic-only service requires a loopback listener')
    if (production or any(tls.values())) and not all(tls.values()):
        raise RuntimeError('mutually authenticated TLS required')
    if production:
        if sys.platform != 'linux':
            raise RuntimeError('Linux code node required')
        require_private_file(tls['ssl_keyfile'])
        root = base.persistent_directory(os.environ.get('SANDBOX_RUNNER_STATE'))
        for suffix in ('', '-journal', '-wal', '-shm'):
            path = root / ('code-attempts.sqlite' + suffix)
            if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
                raise RuntimeError('unexpected state file')
    else:
        if os.environ.get('SANDBOX_CODE_SYNTHETIC_ONLY') != '1':
            raise RuntimeError('development mode requires explicit synthetic-only opt-in')
        root = Path(os.environ['SANDBOX_RUNNER_STATE'])
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != 'nt' and (root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o077):
        raise ValueError('private runner directory required')
    with (root / 'runner.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        engine = Engine(root, os.environ['SANDBOX_RUNNER_IMAGE'], production=production, desktop=desktop)
        uvicorn.run(create_app(engine, runner_token()), host=host,
                    port=int(os.environ.get('SANDBOX_BIND_PORT', '18186')), access_log=False,
                    proxy_headers=False, limit_concurrency=32, timeout_keep_alive=5,
                    ssl_cert_reqs=ssl.CERT_REQUIRED if all(tls.values()) else ssl.CERT_NONE, **tls)


if __name__ == '__main__':
    main()
