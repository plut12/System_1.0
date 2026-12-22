"""One-time, local-only enrollment of three private Docker Desktop v3 volumes.

Run from a Windows Python with cryptography installed. No generated credentials
are written outside the designated volumes. Existing resources are never reused.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import secrets
import subprocess
import sys
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


PIPES = {'npipe:////./pipe/dockerDesktopLinuxEngine', 'npipe:////./pipe/docker_engine'}
IMAGE = 'python:3.11.11-slim'
HOST = 'code.haigong.internal'
VOLUMES = {key: 'haigong-local-v3-' + key for key in ('client', 'server', 'state')}
OWNERS = {'client': 10001, 'server': 65532, 'state': 65532}
FILES = {
    'server': ['runner.token', 'client-ca.pem', 'server.pem', 'server.key',
               'health-client.pem', 'health-client.key', 'server-ca.pem'],
    'client': ['runner.token', 'server-ca.pem', 'client.pem', 'client.key'],
    'state': [],
}


def require(ok):
    if not ok:
        raise RuntimeError('verification failed')


def authority(name, now):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=1825))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    return key, cert


def issue(issuer, name, now, *, server=False):
    signer, ca = issuer
    key = ec.generate_private_key(ec.SECP256R1())
    purpose = ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH
    builder = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
               .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
               .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
               .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
               .add_extension(x509.ExtendedKeyUsage([purpose]), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), critical=False))
    if server:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
    cert = builder.sign(signer, hashes.SHA256())
    cert.verify_directly_issued_by(ca)
    return (cert.public_bytes(serialization.Encoding.PEM).decode('ascii'),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode('ascii'))


def material():
    now = datetime.now(timezone.utc)
    servers = authority('Haigong Desktop Code Server CA', now)
    clients = authority('Haigong Desktop Code Client CA', now)
    cert, key = issue(servers, HOST, now, server=True)
    client_cert, client_key = issue(clients, 'Desktop code worker', now)
    probe_cert, probe_key = issue(clients, 'Desktop code health', now)
    shared = {'runner.token': secrets.token_urlsafe(48),
              'server-ca.pem': servers[1].public_bytes(serialization.Encoding.PEM).decode('ascii')}
    # CA signing keys are never serialized or passed to a container.
    return json.dumps({
        'client': {**shared, 'client.pem': client_cert, 'client.key': client_key},
        'server': {**shared, 'server.pem': cert, 'server.key': key,
                   'client-ca.pem': clients[1].public_bytes(serialization.Encoding.PEM).decode('ascii'),
                   'health-client.pem': probe_cert, 'health-client.key': probe_key},
        'state': {},
    }).encode('ascii')


PREAMBLE = f'files={FILES!r}\nowners={OWNERS!r}\n' + """
import json, os, stat, sys
def require(ok):
    if not ok:
        raise SystemExit(20)
def verify(info, owner, mode):
    require(info.st_uid == info.st_gid == owner and stat.S_IMODE(info.st_mode) == mode)
"""

WRITE = PREAMBLE + """
data = json.load(sys.stdin.buffer)
require(data.keys() == files.keys())
for role, names in files.items():
    require(not os.listdir('/' + role) and set(names) == set(data[role]))
for role, names in files.items():
    root = '/' + role
    owner = owners[role]
    for name in names:
        raw = data[role][name].encode('ascii')
        fd = os.open(root + '/' + name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
        try:
            require(len(raw) > 0 and os.write(fd, raw) == len(raw))
            os.fchmod(fd, 0o400)
            os.fchown(fd, owner, owner)
            os.fsync(fd)
            verify(os.fstat(fd), owner, 0o400)
            require(os.pread(fd, len(raw) + 1, 0) == raw)
        finally:
            os.close(fd)
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fchmod(fd, 0o700)
        os.fchown(fd, owner, owner)
        os.fsync(fd)
        verify(os.fstat(fd), owner, 0o700)
    finally:
        os.close(fd)
"""

CHECK = PREAMBLE + """
import ssl
for role, owner in owners.items():
    if os.getuid() != owner:
        continue
    root = '/' + role
    verify(os.stat(root), owner, 0o700)
    require(set(os.listdir(root)) == set(files[role]))
    for name in files[role]:
        info = os.lstat(root + '/' + name)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 0)
        verify(info, owner, 0o400)
    if role != 'state':
        with open(root + '/runner.token', 'rb') as stream:
            require(len(stream.read()) == 64)
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.load_verify_locations(root + '/server-ca.pem')
        prefix = root + ('/client' if role == 'client' else '/health-client')
        client.load_cert_chain(prefix + '.pem', prefix + '.key')
    if role == 'server':
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_verify_locations(root + '/client-ca.pem')
        server.load_cert_chain(root + '/server.pem', root + '/server.key')
"""


class Local:
    def __init__(self):
        require(os.name == 'nt')
        self.env = {key: value for key, value in os.environ.items() if key.upper() in {
            'PATH', 'SYSTEMROOT', 'PATHEXT', 'TEMP', 'TMP', 'WINDIR', 'PROGRAMFILES', 'PROGRAMDATA',
            'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'DOCKER_CONTEXT', 'DOCKER_HOST'}}
        self.command = ['docker']
        pipe = self.run('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
        require(pipe in PIPES and self.env.get('DOCKER_HOST', pipe) == pipe)
        self.env.pop('DOCKER_CONTEXT', None)
        self.env.pop('DOCKER_HOST', None)
        self.command += ['--host', pipe]
        self.daemon = self.identity()
        self.labels = {'io.haigong.local': 'v3', 'io.haigong.provision': uuid4().hex}
        spec = json.loads(self.run('image', 'inspect', IMAGE))[0]
        self.image = spec['Id']
        require(re.fullmatch(r'sha256:[0-9a-f]{64}', self.image) and spec['Os'] == 'linux'
                and spec['Architecture'] == 'amd64' and not spec['Config'].get('Volumes')
                and not spec['Config'].get('Healthcheck'))

    def run(self, *args, data=None):
        proc = subprocess.run([*self.command, *args], env=self.env, input=data, timeout=45, check=False,
                              stdout=subprocess.PIPE if data is None else subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        require(proc.returncode == 0)
        return proc.stdout.decode().strip() if proc.stdout else ''

    def identity(self):
        info = json.loads(self.run('info', '--format', '{{json .}}'))
        require(info['OperatingSystem'] == 'Docker Desktop' and info['OSType'] == 'linux' and info['ID'])
        return info['ID']

    def existing(self):
        return set(self.run('volume', 'ls', '--format', '{{.Name}}').splitlines()).intersection(VOLUMES.values())

    def verify(self, name):
        info = json.loads(self.run('volume', 'inspect', name))[0]
        require(info['Name'] == name and info['Driver'] == 'local' and not info.get('Options')
                and all(info['Labels'].get(key) == value for key, value in self.labels.items()))

    def create(self, name):
        require(self.identity() == self.daemon and name not in self.existing())
        labels = [part for k, v in self.labels.items() for part in ('--label', k + '=' + v)]
        require(self.run('volume', 'create', '--driver', 'local', *labels, name) == name)
        self.verify(name)

    def helper(self, uid, source, data=None):
        require(self.identity() == self.daemon)
        args = ['run', '--rm', '--pull=never', '--network=none', '--read-only', '--log-driver=none',
                '--security-opt=no-new-privileges:true', '--pids-limit=16', '--memory=128m', '--memory-swap=128m',
                '--ulimit', 'core=0:0', '--user', f'{uid}:{uid}', '--entrypoint=/usr/local/bin/python']
        if uid == 0:
            # Keep only CHOWN from Docker's default capabilities. Never add a capability.
            for cap in ('AUDIT_WRITE', 'DAC_OVERRIDE', 'FOWNER', 'FSETID', 'KILL', 'MKNOD', 'NET_BIND_SERVICE',
                        'NET_RAW', 'SETFCAP', 'SETGID', 'SETPCAP', 'SETUID', 'SYS_CHROOT'):
                args.append('--cap-drop=' + cap)
            args.append('--interactive')
        else:
            args.append('--cap-drop=ALL')
        for role, name in VOLUMES.items():
            if uid in (0, OWNERS[role]):
                self.verify(name)
                args += ['--mount', f'type=volume,source={name},target=/{role},volume-nocopy' + (',readonly' if uid else '')]
        self.run(*args, self.image, '-I', '-B', '-c', source, data=data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--initialize', action='store_true', required=True)
    parser.parse_args()
    stage, created = 'preflight', []
    try:
        local = Local()
        occupied = local.existing()
        if occupied:
            print(json.dumps({'ok': False, 'stage': 'already_exists', 'volumes': sorted(occupied)}))
            return 1
        stage = 'generate'
        payload = material()
        stage = 'provision'
        for name in VOLUMES.values():
            local.create(name)
            created.append(name)
        stage = 'write'
        local.helper(0, WRITE, payload)
        del payload
        stage = 'verify'
        for uid in sorted(set(OWNERS.values())):
            local.helper(uid, CHECK)
    except Exception:
        print(json.dumps({'ok': False, 'stage': stage, 'created': created}))
        return 1
    print(json.dumps({'ok': True, 'volumes': created, 'verified': ['identity', 'contents', 'ownership', 'key_pairs']}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
