"""Private, durable Runner for a single reviewed CSV program per container."""
import asyncio
import csv
import hmac
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.sandbox import contract as c
from app.sandbox.container_io import attached


MAX_RUNNING = 2
MAX_ACTIVE = 12
STATE_RESERVE = 64 * 1024**2


def local_endpoint(endpoint):
    parsed = urlsplit(endpoint)
    if (parsed.scheme != 'unix' or parsed.netloc or parsed.query or parsed.fragment
            or not parsed.path.startswith('/') or '\x00' in parsed.path):
        raise RuntimeError('Production Runner requires a local Unix Docker socket')
    path = Path(parsed.path).resolve(strict=True)
    if not stat.S_ISSOCK(path.stat().st_mode):
        raise RuntimeError('Production Docker endpoint must be a Unix socket')
    return 'unix://' + str(path)


def persistent_directory(value):
    if not value or not Path(value).is_absolute():
        raise RuntimeError('Production Runner requires an explicit absolute state directory')
    path = Path(value)
    if not path.is_dir() or path.resolve() != path or path == path.parent:
        raise RuntimeError('Provision a dedicated persistent state directory before starting the Runner')
    mode = path.stat()
    if mode.st_uid != os.geteuid() or mode.st_mode & 0o077:
        raise RuntimeError('Production Runner state directory must be private to its service account')
    verify_state_mount(path, Path('/proc/self/mountinfo').read_text())
    for name in ('runner.lock', 'attempts.sqlite', 'attempts.sqlite-wal', 'attempts.sqlite-shm', 'attempts.sqlite-journal'):
        entry = path / name
        if entry.is_symlink() or (entry.exists() and (not entry.is_file() or entry.stat().st_nlink != 1)):
            raise RuntimeError('Unexpected entry in private Runner state directory')
    return path


def verify_state_mount(path, mountinfo):
    if any(path.is_relative_to(p) for p in ('/tmp', '/var/tmp', '/run', '/dev', '/proc', '/sys')):
        raise RuntimeError('Production Runner state must survive reboot')
    best, filesystem = -1, None
    for line in mountinfo.splitlines():
        left, right = line.split(' - ', 1)
        mount = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), left.split()[4])
        if path.is_relative_to(mount) and len(mount) >= best:
            best, filesystem = len(mount), right.split()[0]
    if filesystem is None or filesystem in {'tmpfs', 'ramfs', 'overlay', 'rootfs', 'aufs'}:
        raise RuntimeError('Production Runner requires disk-backed persistent storage')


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
    protocol: Literal[2]
    ledger_id: UUID
    create_before: int = Field(gt=0)
    approval_id: str = Field(min_length=1, max_length=128)


class ExecutionPermit(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    ledger_id: UUID
    manifest_sha256: str = Field(pattern=c.SHA)
    generation: int = Field(ge=1)
    seq: int = Field(ge=1, le=2**63-1)
    not_after: float


class Engine:
    def __init__(self, root: Path, image: str, *, production=False):
        if not c.IMAGE.fullmatch(image):
            raise ValueError('Runner image must be pinned by ID')
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root, self.image = root.resolve(), image
        self.production = production
        self.docker_args = ['docker']
        self.docker_env = None
        self.daemon_id = None
        self.db = self.root / 'attempts.sqlite'
        self.prefix = 'hgcsv-' + c.sha(str(self.root).encode())[:12]
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=MAX_RUNNING)
        self.running: dict[str, tuple[float, float]] = {}
        self.ledger_id = ''
        self.upload_slots = threading.BoundedSemaphore(2)
        self.clock_anchor = (time.time(), time.monotonic())

    @contextmanager
    def connection(self):
        with self.lock:
            established = self.production and bool(self.ledger_id)
            db = sqlite3.connect(self.db.as_uri() + '?mode=rw' if established else self.db, timeout=3, uri=established)
            db.row_factory = sqlite3.Row
            try:
                if established:
                    ident = db.execute('SELECT ledger_id FROM identity WHERE id=1').fetchone()
                    if not ident or ident[0] != self.ledger_id:
                        raise RuntimeError('Runner ledger identity changed')
                with db:
                    yield db
            finally:
                db.close()

    def initialize(self):
        if self.production:
            self.pin_local_engine()
            self.daemon_id = self.verify_node()
            if shutil.disk_usage(self.root).free < STATE_RESERVE + c.INPUT_LIMIT:
                raise RuntimeError('Insufficient Runner state disk capacity')
        else:
            self.docker('image', 'inspect', self.image, timeout=12)
            security = json.loads(self.docker('info', '--format', '{{json .SecurityOptions}}', timeout=12).stdout)
            if not any('name=seccomp' in option and 'unconfined' not in option for option in security or []):
                raise RuntimeError('Docker must enforce its default seccomp profile')
        self.initialize_ledger()
        if self.production:
            self.check_owned_resources(before_recovery=True)
            with self.connection() as db:
                db.execute('CREATE TABLE IF NOT EXISTS node_binding (id INTEGER PRIMARY KEY CHECK(id=1), daemon_id TEXT NOT NULL)')
                binding = db.execute('SELECT daemon_id FROM node_binding WHERE id=1').fetchone()
                if binding is None:
                    if db.execute("SELECT 1 FROM attempts WHERE phase IN ('running','stopping','unknown') LIMIT 1").fetchone():
                        raise RuntimeError('Existing attempts must be reconciled on their original Docker engine before enrollment')
                    db.execute('INSERT INTO node_binding VALUES (1,?)', (self.daemon_id,))
                elif binding[0] != self.daemon_id:
                    raise RuntimeError('Runner ledger belongs to another Docker engine')
        with self.connection() as db:
            rows = db.execute("SELECT id FROM attempts WHERE phase IN ('running','stopping','unknown')").fetchall()
        for row in rows:
            self.cancel(row['id'], recovery=True)
        self.check_owned_resources()

    def pin_local_engine(self):
        if sys.platform != 'linux':
            raise RuntimeError('Production Runner requires a Linux node')
        configured = os.environ.get('DOCKER_HOST')
        explicit = local_endpoint(configured) if configured else None
        if not explicit or os.environ.get('DOCKER_CONTEXT'):
            result = self.docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}', timeout=5)
            endpoint = local_endpoint(result.stdout.decode().strip())
        else:
            endpoint = explicit
        self.docker_args = ['docker', '--host', endpoint]
        self.docker_env = {key: value for key, value in os.environ.items()
                           if key not in {'DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH'}
                           and not key.startswith('SANDBOX_')}

    def verify_node(self):
        info = json.loads(self.docker('info', '--format', '{{json .}}', timeout=5).stdout)
        daemon = info.get('ID')
        options = [set(o.split(',')) for o in info.get('SecurityOptions') or []]
        if (not isinstance(daemon, str) or not daemon or info.get('OSType') != 'linux'
                or not any('name=seccomp' in o and 'profile=builtin' in o for o in options)
                or not all(info.get(k) is True for k in ('MemoryLimit','SwapLimit','CpuCfsPeriod','CpuCfsQuota','PidsLimit'))
                or info.get('NCPU', 0) < 1 or info.get('MemTotal', 0) < 1024**3):
            raise RuntimeError('Docker Engine isolation or resource requirements are unavailable')
        if self.daemon_id and daemon != self.daemon_id:
            raise RuntimeError('Runner Docker engine identity changed')
        spec = self.inspect('image', self.image)
        if not spec or spec.get('Id') != self.image or spec.get('Os') != 'linux':
            raise RuntimeError('Pinned Linux image is unavailable')
        return daemon

    def check_owned_resources(self, *, before_recovery=False):
        """A missing or inconsistent ledger must not authorize deletion or new work."""
        owned = set()
        label = 'label=io.haigong.sandbox.ledger=' + self.ledger_id
        for command, template in [(('container', 'ls', '-a'), '{{.Names}}'), (('volume', 'ls'), '{{.Name}}')]:
            names = set(self.docker(*command, '--filter', label, '--format', template, timeout=12).stdout.decode().splitlines())
            if self.production:
                # A restored/new ledger may have a different UUID but the same data-directory namespace.
                names.update(self.docker(*command, '--filter', 'name=' + self.prefix + '-', '--format', template,
                                         timeout=12).stdout.decode().splitlines())
            for name in names:
                ident = name.removeprefix(self.prefix + '-').rsplit('-', 1)[0]
                if name not in self.names(str(UUID(ident))):
                    raise RuntimeError('Unrecognized resource in sandbox ledger')
                owned.add((ident, command[0], name))
        with self.connection() as db:
            allowed = {'running', 'stopping', 'unknown'} if before_recovery else {'unknown'}
            for ident, kind, name in owned:
                row = db.execute('SELECT phase,manifest FROM attempts WHERE id=?', (ident,)).fetchone()
                if not row or row['phase'] not in allowed:
                    raise RuntimeError('Sandbox resources need manual reconciliation')
                if self.production:
                    spec = self.inspect(kind, name)
                    if spec is None:
                        raise RuntimeError('Sandbox inventory changed during startup')
                    if not self.owns(spec, kind, ident, json.loads(row['manifest']).get('protocol', 1) == 1):
                        raise RuntimeError('Sandbox resource ownership does not match the ledger')

    def initialize_ledger(self):
        with self.connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS identity (id INTEGER PRIMARY KEY CHECK(id=1), ledger_id TEXT NOT NULL)')
            db.execute('INSERT OR IGNORE INTO identity VALUES (1,?)', (str(uuid4()),))
            self.ledger_id = db.execute('SELECT ledger_id FROM identity WHERE id=1').fetchone()[0]
            if str(UUID(self.ledger_id)) != self.ledger_id:
                raise RuntimeError('Invalid Runner ledger identity')
            db.execute('CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, manifest TEXT NOT NULL, phase TEXT NOT NULL, '
                       'deadline REAL NOT NULL, input BLOB, output BLOB, error TEXT, cleaned INTEGER NOT NULL DEFAULT 0)')
            existing = {r['name'] for r in db.execute('PRAGMA table_info(attempts)')}
            for name, definition in {'last_seq': 'INTEGER NOT NULL DEFAULT 0', 'last_permit': 'TEXT',
                                     'closed_at': 'REAL', 'result_state': "TEXT NOT NULL DEFAULT 'none'",
                                     'result_sha': 'TEXT', 'result_size': 'INTEGER',
                                     'profile_verified': 'INTEGER NOT NULL DEFAULT 0'}.items():
                if name not in existing:
                    db.execute(f'ALTER TABLE attempts ADD COLUMN {name} {definition}')
            # Preserve verifiable v1 results before pruning their BLOBs.
            for row in db.execute("SELECT id,output FROM attempts WHERE phase='sealed' AND result_sha IS NULL AND output IS NOT NULL"):
                db.execute("UPDATE attempts SET result_sha=?, result_size=?, result_state='sealed' WHERE id=?",
                           (c.sha(row['output']), len(row['output']), row['id']))
            db.execute("UPDATE attempts SET result_sha=error, result_state='acknowledged' WHERE phase='acknowledged' "
                       "AND result_sha IS NULL AND length(error)=64")
            db.execute("CREATE INDEX IF NOT EXISTS attempts_due ON attempts(phase,deadline)")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS attempts_action_generation ON attempts("
                       "json_extract(manifest,'$.org_id'), json_extract(manifest,'$.action_id'), json_extract(manifest,'$.generation')) "
                       "WHERE json_extract(manifest,'$.protocol')=2")
            if self.production and db.execute("SELECT 1 FROM attempts WHERE json_extract(manifest,'$.protocol')=2 AND "
                                              "json_extract(manifest,'$.ledger_id') IS NOT ? LIMIT 1", (self.ledger_id,)).fetchone():
                raise RuntimeError('Runner attempts belong to a different ledger')

    def docker(self, *args, timeout=4, data=None, check=True):
        return subprocess.run([*self.docker_args, *args], env=self.docker_env,
                              timeout=timeout, input=data, capture_output=True, check=check)

    def owns(self, spec, kind, ident, legacy):
        labels = (spec if kind == 'volume' else spec['Config']).get('Labels') or {}
        ledger = labels.get('io.haigong.sandbox.ledger')
        return labels.get('io.haigong.sandbox.attempt') == ident and (ledger == self.ledger_id or legacy and ledger is None)

    def names(self, ident):
        prefix = self.prefix + '-' + ident
        return prefix + '-in', prefix + '-prep', prefix + '-job'

    def inspect(self, kind, name):
        result = self.docker(kind, 'inspect', name, check=False)
        if result.returncode:
            if b'no such' in result.stderr.lower():
                return None
            raise RuntimeError('unable to inspect sandbox resource')
        return json.loads(result.stdout)[0]

    def cleanup(self, ident):
        volume, prep, compute = self.names(ident)
        try:
            if self.production:
                current = self.docker('info', '--format', '{{.ID}}', timeout=5).stdout.decode().strip()
                if not self.daemon_id or current != self.daemon_id:
                    return False
            with self.connection() as db:
                row = db.execute('SELECT manifest FROM attempts WHERE id=?', (ident,)).fetchone()
                if row is None:
                    return False
                legacy = json.loads(row['manifest']).get('protocol', 1) == 1
            for kind, name in [('container', compute), ('container', prep), ('volume', volume)]:
                spec = self.inspect(kind, name)
                if spec is None:
                    continue
                if not self.owns(spec, kind, ident, legacy):
                    return False
                args = ['volume', 'rm', name] if kind == 'volume' else ['container', 'rm', '-f', spec['Id']]
                result = self.docker(*args, check=False)
                if result.returncode and b'no such' not in result.stderr.lower():
                    return False
            return True
        except (OSError, subprocess.TimeoutExpired, ValueError, RuntimeError, KeyError):
            return False

    def prune(self, db):
        now = time.time()
        db.execute("UPDATE attempts SET output=NULL, result_state='expired' WHERE result_state='sealed' AND deadline <= ?", (now,))
        db.execute("UPDATE attempts SET input=NULL, phase='stopped', cleaned=1, closed_at=? "
                   "WHERE phase IN ('created','input_ready') AND deadline <= ?", (now, now))
        # Unreconciled case identities outlive result bytes. Only acknowledged rows can be forgotten.
        db.execute("DELETE FROM attempts WHERE result_state='acknowledged' AND cleaned=1 AND closed_at < ?", (now - 86400,))

    def row(self, db, ident, *, blob=None):
        self.prune(db)
        columns = ('id,manifest,phase,deadline,error,cleaned,last_seq,last_permit,closed_at,'
                   'result_state,result_sha,result_size,profile_verified')
        if blob == 'input':
            columns += ',input'
        elif blob == 'output':
            columns += ',output'
        row = db.execute(f'SELECT {columns} FROM attempts WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise HTTPException(404, 'attempt_not_found')
        return row

    def status(self, ident):
        with self.connection() as db:
            row = self.row(db, ident)
            manifest = json.loads(row['manifest'])
            return {'phase': row['phase'], 'error': None if row['phase']=='acknowledged' else row['error'],
                    'cleaned': bool(row['cleaned']), 'closed': row['closed_at'] is not None,
                    'closed_at': row['closed_at'], 'manifest_sha256': c.digest(manifest),
                    'ledger_id': self.ledger_id, 'protocol': manifest.get('protocol', 1),
                    'generation': manifest.get('generation'), 'profile_verified': bool(row['profile_verified']),
                    'result_state': row['result_state'],
                    'result': {'size': row['result_size'], 'sha256': row['result_sha']} if row['result_sha'] else None}

    def ensure_ledger(self, manifest):
        if str(manifest.ledger_id) != self.ledger_id:
            raise HTTPException(409, 'runner_ledger_changed')

    def _verified_sample(self):
        wall, mono = time.time(), time.monotonic()
        anchor_wall, anchor_mono = self.clock_anchor
        if abs((wall - anchor_wall) - (mono - anchor_mono)) > c.CLOCK_MARGIN:
            raise HTTPException(503, 'runner_clock_uncertain')
        return wall, mono

    def verified_clock(self):
        with self.lock:
            return self._verified_sample()[0]

    def refresh_idle_clock(self, db):
        # Called under connection()'s lock. Small VM clock corrections accumulate
        # across idle periods. Never move the baseline of an outstanding attempt.
        if self.running or db.execute(
            "SELECT 1 FROM attempts WHERE closed_at IS NULL OR cleaned=0 OR result_state='sealed' LIMIT 1"
        ).fetchone():
            return
        try:
            self.clock_anchor = self._verified_sample()
        except HTTPException:
            # Keep rejecting work after a clock step. Cleanup must still run.
            return

    def readiness(self):
        status = {'ready': False, 'reason': 'node_unavailable', 'protocol': c.PROTOCOL,
                  'capacity': {'running': None, 'max_running': MAX_RUNNING, 'active': None, 'max_active': MAX_ACTIVE,
                               'state_free_bytes': None},
                  'backlog': {'stopping': None, 'unknown': None, 'sealed': None}}
        try:
            self.verified_clock()
            if self.production:
                if not self.daemon_id or not self.ledger_id:
                    return status
                self.verify_node()
            else:
                self.docker('info', '--format', '{{.OSType}}', timeout=5)
            with self.connection() as db:
                metrics = db.execute("SELECT count(*) FILTER (WHERE phase IN ('created','input_ready','running','stopping',"
                                     "'unknown') OR result_state='sealed'),count(*) FILTER (WHERE phase='stopping'),"
                                     "count(*) FILTER (WHERE phase='unknown'),count(*) FILTER (WHERE result_state='sealed'),"
                                     "coalesce(sum(json_extract(manifest,'$.input_size')) FILTER (WHERE phase='created'),0) FROM attempts").fetchone()
                active, stopping, unknown, sealed, reserved = metrics
                running = len(self.running)
            free = shutil.disk_usage(self.root).free
            status['capacity'].update(running=running, active=active, state_free_bytes=free)
            status['backlog'].update(stopping=stopping, unknown=unknown, sealed=sealed)
            if unknown:
                status['reason'] = 'recovery'
            elif free < STATE_RESERVE + reserved + c.INPUT_LIMIT or active >= MAX_ACTIVE or running >= MAX_RUNNING:
                status['reason'] = 'capacity'
            else:
                status.update(ready=True, reason='ready')
        except (OSError, subprocess.SubprocessError, sqlite3.Error, RuntimeError, HTTPException, ValueError, KeyError, TypeError):
            pass
        return status

    def require_node(self):
        if self.production and self.readiness()['reason'] in {'node_unavailable', 'recovery'}:
            raise HTTPException(503, 'runner_not_ready')

    def create(self, ident, manifest):
        self.require_node()
        self.ensure_ledger(manifest)
        if manifest.image != self.image or manifest.profile != c.digest(c.PROFILE):
            raise HTTPException(409, 'runner_profile_mismatch')
        payload = manifest.model_dump(mode='json')
        now = self.verified_clock()
        with self.connection() as db:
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
                                   "FROM attempts WHERE json_extract(manifest,'$.protocol')=2 AND "
                                   "json_extract(manifest,'$.org_id')=? AND json_extract(manifest,'$.action_id')=? "
                                   "ORDER BY generation DESC LIMIT 1", (str(manifest.org_id), str(manifest.action_id))).fetchone()
                if older and (older['generation'] >= manifest.generation or older['closed_at'] is None or not older['cleaned']):
                    raise HTTPException(409, 'action_generation_not_closed')
                active = db.execute("SELECT count(*),coalesce(sum(json_extract(manifest,'$.org_id')=?),0), "
                                    "coalesce(sum(CASE WHEN phase='created' THEN json_extract(manifest,'$.input_size') ELSE 0 END),0) "
                                    "FROM attempts WHERE phase IN ('created','input_ready','running','stopping','unknown') OR result_state='sealed'",
                                    (str(manifest.org_id),)).fetchone()
                required_space = STATE_RESERVE + active[2] + manifest.input_size
                if active[0] >= MAX_ACTIVE or active[1] >= 8 or shutil.disk_usage(self.root).free < required_space:
                    raise HTTPException(429, 'runner_capacity')
                try:
                    db.execute('INSERT INTO attempts (id,manifest,phase,deadline) VALUES (?,?,?,?)',
                               (ident, json.dumps(payload), 'created', min(manifest.create_before, now+c.CREATE_WINDOW)))
                except sqlite3.IntegrityError:
                    raise HTTPException(409, 'action_generation_already_registered') from None
        return self.status(ident)

    def input_size(self, ident):
        with self.connection() as db:
            row = self.row(db, ident)
            if row['closed_at'] is not None or row['phase'] not in {'created','input_ready'}:
                raise HTTPException(409, 'input_closed')
            return json.loads(row['manifest'])['input_size']

    def transfer(self, ident, raw):
        with self.connection() as db:
            row = self.row(db, ident)
            manifest = json.loads(row['manifest'])
            if row['closed_at'] is not None or row['phase'] not in {'created','input_ready'} or manifest.get('protocol') != 2:
                raise HTTPException(409, 'input_closed')
            if len(raw) != manifest['input_size'] or c.sha(raw) != manifest['input_sha256']:
                raise HTTPException(422, 'input_digest_mismatch')
            if row['phase'] == 'created':
                db.execute("UPDATE attempts SET input=?, phase='input_ready' WHERE id=?", (raw, ident))
        return self.status(ident)

    def validate_permit(self, row, permit):
        manifest = json.loads(row['manifest'])
        if (manifest.get('protocol') != 2 or str(permit.ledger_id) != self.ledger_id or
                manifest.get('generation') != permit.generation or c.digest(manifest) != permit.manifest_sha256):
            raise HTTPException(409, 'execution_permit_mismatch')
        remaining = permit.not_after - self.verified_clock()
        if not math.isfinite(remaining) or remaining <= c.CLOCK_MARGIN or remaining > c.LEASE_SECONDS + 1:
            raise HTTPException(409, 'execution_permit_expired')
        return time.monotonic() + min(c.LEASE_SECONDS, remaining - c.CLOCK_MARGIN)

    def start(self, ident, permit):
        # Hold the process lock across the durable transition and dispatch. A failed
        # SQLite commit must never release an already scheduled container operation.
        self.require_node()
        with self.lock:
            dispatch = False
            with self.connection() as db:
                row = self.row(db, ident)
                end = self.validate_permit(row, permit)
                if row['closed_at'] is not None or row['phase'] in {'stopped','stopping','unknown'}:
                    raise HTTPException(409, 'attempt_closed')
                if row['phase'] == 'input_ready':
                    if len(self.running) >= MAX_RUNNING:
                        raise HTTPException(429, 'runner_capacity')
                    db.execute("UPDATE attempts SET phase='running',last_seq=?,last_permit=? WHERE id=?",
                               (permit.seq, c.digest(permit.model_dump(mode='json')), ident))
                    dispatch = True
                elif row['phase'] == 'created':
                    raise HTTPException(409, 'input_not_ready')
            if dispatch:
                self.running[ident] = (end, time.monotonic() + c.HARD_SECONDS)
                try:
                    self.pool.submit(self.run, ident)
                except RuntimeError:
                    self.running.pop(ident, None)
                    with self.connection() as db:
                        db.execute("UPDATE attempts SET phase='failed',closed_at=?,cleaned=1,input=NULL,"
                                   "error='SANDBOX_ISOLATION_UNAVAILABLE' WHERE id=?", (time.time(), ident))
                    raise HTTPException(503, 'runner_unavailable') from None
        return self.status(ident)

    def renew(self, ident, permit):
        with self.lock:
            new_deadlines = None
            with self.connection() as db:
                row = self.row(db, ident)
                end = self.validate_permit(row, permit)
                if row['closed_at'] is not None or row['phase'] in {'stopped','stopping','unknown'}:
                    raise HTTPException(409, 'attempt_closed')
                if ident in self.running:
                    lease, hard = self.running[ident]
                    fingerprint = c.digest(permit.model_dump(mode='json'))
                    if (time.monotonic() >= min(lease, hard) or permit.seq < row['last_seq']
                            or (permit.seq == row['last_seq'] and fingerprint != row['last_permit'])):
                        raise HTTPException(409, 'stale_renewal')
                    if permit.seq > row['last_seq']:
                        db.execute('UPDATE attempts SET last_seq=?,last_permit=? WHERE id=?', (permit.seq, fingerprint, ident))
                        new_deadlines = min(end, hard), hard
                elif row['phase'] not in {'sealed','failed','acknowledged'}:
                    raise HTTPException(409, 'attempt_not_running')
            if new_deadlines is not None:
                if time.monotonic() >= min(lease, hard):
                    raise HTTPException(409, 'stale_renewal')
                self.running[ident] = new_deadlines
        return self.status(ident)

    def cancel(self, ident, manifest=None, *, recovery=False, ledger=None, manifest_sha=None):
        if manifest:
            self.ensure_ledger(manifest)
        with self.connection() as db:
            self.prune(db)
            row = db.execute('SELECT manifest FROM attempts WHERE id=?', (ident,)).fetchone()
            if row is None:
                if not manifest:
                    raise HTTPException(404, 'attempt_not_found')
                try:
                    db.execute("INSERT INTO attempts(id,manifest,phase,deadline,closed_at) VALUES(?,?,'stopping',?,?)",
                               (ident, manifest.model_dump_json(), time.time(), time.time()))
                except sqlite3.IntegrityError:
                    raise HTTPException(409, 'action_generation_already_registered') from None
            else:
                previous = json.loads(row['manifest'])
                if manifest and previous != manifest.model_dump(mode='json'):
                    raise HTTPException(409, 'attempt_manifest_changed')
                if not manifest and not recovery and previous.get('protocol') == 2:
                    raise HTTPException(409, 'manifest_required')
                if (not manifest and not recovery and (self.production or ledger or manifest_sha)
                        and (ledger != self.ledger_id or manifest_sha != c.digest(previous))):
                    raise HTTPException(409, 'legacy_cancel_identity_mismatch')
            db.execute("UPDATE attempts SET closed_at=coalesce(closed_at,?), input=NULL, output=NULL,"
                       "result_state=CASE WHEN result_state='sealed' THEN 'discarded' ELSE result_state END WHERE id=?",
                       (time.time(), ident))
            if ident in self.running:
                self.running[ident] = (0, 0)
                db.execute("UPDATE attempts SET phase='stopping' WHERE id=?", (ident,))
                busy = True
            else:
                db.execute("UPDATE attempts SET phase='stopping' WHERE id=? AND phase!='acknowledged'", (ident,))
                busy = False
        if not busy:
            cleaned = self.cleanup(ident)
            with self.connection() as db:
                phase = 'stopped' if cleaned else 'unknown'
                db.execute("UPDATE attempts SET phase=CASE WHEN result_state='acknowledged' AND ? THEN 'acknowledged' "
                           "ELSE ? END, cleaned=? WHERE id=?", (cleaned, phase, cleaned, ident))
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
        program = c.PREPARE if prepare else c.PROGRAM.decode()
        args = [*c.PROFILE['argv'], program, *(prepare or [])]
        self.docker('create', '--name', name, '--label', f'io.haigong.sandbox.attempt={ident}',
            '--label', f'io.haigong.sandbox.ledger={self.ledger_id}',
            '--pull=never', '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges:true',
            '--user', user, '--memory=256m', '--memory-swap=256m', '--cpus=0.5', '--pids-limit=32',
            '--log-driver=none', '--tmpfs', '/work:' + c.PROFILE['tmpfs']['/work'], '--mount', mount,
            '--entrypoint=' + c.PROFILE['python'], *(['--interactive'] if prepare else []), self.image, *args)
        spec = self.inspect('container', name)
        if not spec:
            raise RuntimeError('no container available for profile verification')
        config, host = spec['Config'], spec['HostConfig']
        labels = config.get('Labels') or {}
        security = {o.lower().replace('=', ':') for o in host.get('SecurityOpt') or []}
        if (spec['Image'] != self.image or config['User'] != user or config.get('Tty') is not False
                or config.get('Entrypoint') != [c.PROFILE['python']] or config.get('Cmd') != args
                or spec.get('Path') != c.PROFILE['python'] or spec.get('Args') != args
                or config.get('OpenStdin') is not bool(prepare)
                or labels.get('io.haigong.sandbox.ledger') != self.ledger_id
                or labels.get('io.haigong.sandbox.attempt') != ident
                or host['NetworkMode'] != 'none' or not host['ReadonlyRootfs'] or host['Privileged']
                or host.get('Binds') or host.get('VolumesFrom') or host.get('CapAdd') or host.get('Devices')
                or host.get('DeviceRequests') or host.get('DeviceCgroupRules')
                or any(host.get(k) == 'host' for k in ('PidMode', 'IpcMode', 'UTSMode'))
                or {cap.upper().removeprefix('CAP_') for cap in host.get('CapDrop') or []} != {'ALL'}
                or security not in ({'no-new-privileges:true'}, {'no-new-privileges'})
                or host['PidsLimit'] != c.PROFILE['pids'] or host['Memory'] != c.PROFILE['memory']
                or host['MemorySwap'] != c.PROFILE['memory_swap'] or host['NanoCpus'] != c.PROFILE['nano_cpus']
                or host['LogConfig']['Type'] != 'none'):
            raise RuntimeError('container isolation profile mismatch')
        mounts = [item for item in spec['Mounts'] if not (item['Type'] == 'tmpfs' and item['Destination'] == '/work')]
        declared = host.get('Mounts') or []
        if (len(mounts) != 1 or mounts[0]['Type'] != 'volume' or mounts[0]['Name'] != volume
                or mounts[0]['Destination'] != '/input' or mounts[0]['RW'] != bool(prepare)
                or len(declared) != 1 or not (declared[0].get('VolumeOptions') or {}).get('NoCopy')):
            raise RuntimeError('container mount profile mismatch')
        tmpfs = host.get('Tmpfs') or {}
        options = set(tmpfs.get('/work', '').lower().split(','))
        size_options = options - {'rw', 'noexec', 'nodev', 'nosuid'}
        if (set(tmpfs) != {'/work'} or not {'rw', 'noexec', 'nodev', 'nosuid'}.issubset(options)
                or size_options not in ({'size=16m'}, {'size=16384k'}, {'size=16777216'})):
            raise RuntimeError('container tmpfs profile mismatch')
        if self.production and not c.SHA.fullmatch(spec.get('Id', '')):
            raise RuntimeError('container identity unavailable')
        return spec.get('Id') or name

    def process(self, ident, name, data=None):
        self.permitted(ident)
        args = [*self.docker_args, 'start', '-a', *(['-i'] if data is not None else []), name]
        output = attached(args, data, lambda: self.permitted(ident), env=self.docker_env)
        state = (self.inspect('container', name) or {}).get('State') or {}
        if state.get('Status') != 'exited' or state.get('ExitCode') != 0 or state.get('OOMKilled'):
            raise ValueError('missing successful container exit receipt')
        return output

    def run(self, ident):
        phase, error, output = 'failed', None, None
        volume, prep, compute = self.names(ident)
        try:
            with self.connection() as db:
                row = self.row(db, ident, blob='input')
                metadata, data = json.loads(row['manifest']), row['input']
            self.permitted(ident)
            if self.inspect('volume', volume) is not None:
                raise RuntimeError('sandbox volume already exists')
            self.docker('volume', 'create', '--label', f'io.haigong.sandbox.attempt={ident}',
                        '--label', f'io.haigong.sandbox.ledger={self.ledger_id}', volume)
            volume_spec = self.inspect('volume', volume) or {}
            volume_labels = volume_spec.get('Labels') or {}
            if (volume_spec.get('Driver') != 'local' or volume_spec.get('Options')
                    or volume_labels.get('io.haigong.sandbox.attempt') != ident
                    or volume_labels.get('io.haigong.sandbox.ledger') != self.ledger_id):
                raise RuntimeError('unverified sandbox volume')
            prep_id = self.isolated(ident, prep, volume, prepare=[str(metadata['input_size']), metadata['input_sha256']])
            self.process(ident, prep_id, data)
            compute_id = self.isolated(ident, compute, volume)
            with self.connection() as db:
                db.execute('UPDATE attempts SET profile_verified=1 WHERE id=?', (ident,))
            output = self.process(ident, compute_id)
            c.validate_result(output)
            self.permitted(ident)
            phase = 'sealed'
        except TimeoutError:
            error = 'SANDBOX_DEADLINE'
        except (ValueError, csv.Error):
            error = 'SANDBOX_INVALID_RESULT'
        except (OSError, subprocess.SubprocessError, RuntimeError, KeyError, TypeError):
            error = 'SANDBOX_ISOLATION_UNAVAILABLE'
        finally:
            cleaned = self.cleanup(ident)
            with self.connection() as db:
                if self.running.pop(ident, None) == (0, 0):
                    phase = 'stopped'
                if not cleaned:
                    phase, error = 'unknown', 'SANDBOX_OUTCOME_UNKNOWN'
                if phase != 'sealed':
                    output = None
                result_state = 'sealed' if output is not None else 'none'
                db.execute('UPDATE attempts SET phase=?, input=NULL, output=?, error=?, cleaned=?, deadline=?, '
                           'result_state=?,result_sha=?,result_size=? WHERE id=?',
                           (phase, output, error, cleaned, time.time() + c.RESULT_TTL, result_state,
                            c.sha(output) if output is not None else None, len(output) if output is not None else None, ident))

    def acknowledge(self, ident, digest, ledger, manifest_sha):
        with self.connection() as db:
            row = self.row(db, ident)
            manifest = json.loads(row['manifest'])
            if ((self.production or manifest.get('protocol') == 2 or ledger or manifest_sha)
                    and (ledger != self.ledger_id or manifest_sha != c.digest(manifest))):
                raise HTTPException(409, 'ack_identity_mismatch')
            if (not row['cleaned'] or digest != row['result_sha']
                    or row['result_state'] not in {'sealed', 'expired', 'acknowledged'}):
                raise HTTPException(409, 'result_digest_mismatch')
            db.execute("UPDATE attempts SET phase='acknowledged', result_state='acknowledged', "
                       "closed_at=coalesce(closed_at,?), output=NULL WHERE id=?", (time.time(), ident))
        return {'acknowledged': True, 'ledger_id': self.ledger_id, 'manifest_sha256': c.digest(manifest)}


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

    @app.middleware('http')
    async def authenticated(request, call_next):
        if engine.production and request.scope['scheme'] != 'https':
            return Response(status_code=403)
        if not hmac.compare_digest(request.headers.get('authorization', '').encode(), ('Bearer ' + token).encode()):
            return Response(status_code=401)
        return await call_next(request)

    @app.get('/health')
    def health():
        return {'image': engine.image, 'profile': c.digest(c.PROFILE), 'protocol': c.PROTOCOL, 'ledger_id': engine.ledger_id,
                'production': engine.production,
                'server_time': time.time(), 'clock_margin_seconds': c.CLOCK_MARGIN}

    @app.get('/ready')
    def ready(response: Response):
        status = engine.readiness()
        response.status_code = 200 if status['ready'] else 503
        response.headers['Cache-Control'] = 'no-store'
        return status

    @app.put('/attempts/{ident}')
    def create(ident: UUID, manifest: Manifest):
        return engine.create(str(ident), manifest)

    @app.put('/attempts/{ident}/input')
    async def upload(ident: UUID, request: Request):
        limit = engine.input_size(str(ident))
        if not engine.upload_slots.acquire(blocking=False):
            raise HTTPException(429, 'upload_capacity')
        try:
            raw = bytearray()
            async with asyncio.timeout(c.CREATE_WINDOW):
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > limit:
                        raise HTTPException(413, 'input_too_large')
                    raw.extend(chunk)
            return engine.transfer(str(ident), bytes(raw))
        except TimeoutError:
            raise HTTPException(408, 'input_deadline') from None
        finally:
            engine.upload_slots.release()

    @app.post('/attempts/{ident}/start')
    def start(ident: UUID, permit: ExecutionPermit):
        return engine.start(str(ident), permit)

    @app.post('/attempts/{ident}/renew')
    def renew(ident: UUID, permit: ExecutionPermit):
        return engine.renew(str(ident), permit)

    @app.post('/attempts/{ident}/cancel')
    def cancel(ident: UUID, manifest: Manifest | None = None,
               ledger: str | None = Header(default=None, alias='X-Ledger-Id'),
               manifest_sha: str | None = Header(default=None, alias='X-Manifest-SHA256')):
        return engine.cancel(str(ident), manifest, ledger=ledger, manifest_sha=manifest_sha)

    @app.get('/attempts/{ident}')
    def status(ident: UUID):
        return engine.status(str(ident))

    @app.get('/attempts/{ident}/result')
    def result(ident: UUID):
        with engine.connection() as db:
            row = engine.row(db, str(ident), blob='output')
            if row['result_state'] != 'sealed' or row['phase'] != 'sealed' or not row['cleaned']:
                raise HTTPException(409, 'result_not_available')
            return Response(row['output'], media_type='text/csv', headers={'X-Result-SHA256': row['result_sha'],
                            'X-Ledger-Id': engine.ledger_id, 'X-Manifest-SHA256': c.digest(json.loads(row['manifest']))})

    @app.post('/attempts/{ident}/ack')
    def ack(ident: UUID, digest: str = Header(alias='X-Result-SHA256'),
            ledger: str | None = Header(default=None, alias='X-Ledger-Id'),
            manifest_sha: str | None = Header(default=None, alias='X-Manifest-SHA256')):
        return engine.acknowledge(str(ident), digest, ledger, manifest_sha)

    return app


def main():
    import ssl
    import uvicorn
    from app.sandbox.credentials import is_production, require_private_file, runner_token

    production = is_production()
    host = os.environ.get('SANDBOX_BIND_HOST', '127.0.0.1')
    tls = {name: os.environ.get(var) for name, var in [('ssl_keyfile', 'SANDBOX_TLS_KEY'),
        ('ssl_certfile', 'SANDBOX_TLS_CERT'), ('ssl_ca_certs', 'SANDBOX_TLS_CA')]}
    if (production or host != '127.0.0.1' or any(tls.values())) and not all(tls.values()):
        raise RuntimeError('Runner binding requires a complete mutually authenticated TLS configuration')
    if production:
        if sys.platform != 'linux':
            raise RuntimeError('Production Runner requires a Linux node')
        require_private_file(tls['ssl_keyfile'])
        root = persistent_directory(os.environ.get('SANDBOX_RUNNER_STATE'))
    else:
        root = Path(os.environ['SANDBOX_RUNNER_STATE'])
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = runner_token()
    if os.name != 'nt' and (root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o077):
        raise ValueError('Runner state directory must be private to its service account')
    with (root / 'runner.lock').open('a+b') as process_lock:
        if os.name == 'nt':
            import msvcrt
            process_lock.seek(0)
            msvcrt.locking(process_lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(process_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        engine = Engine(root, os.environ['SANDBOX_RUNNER_IMAGE'], production=production)
        uvicorn.run(create_app(engine, token), host=host,
                    port=int(os.environ.get('SANDBOX_BIND_PORT', '18185')), access_log=False,
                    proxy_headers=False,
                    limit_concurrency=64, timeout_keep_alive=5,
                    ssl_cert_reqs=ssl.CERT_REQUIRED if all(tls.values()) else ssl.CERT_NONE, **tls)


if __name__ == '__main__':
    main()
