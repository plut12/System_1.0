"""Prepare one desktop HTTPS volume. No edits to application pins or Windows trust."""
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

HOST = 'haigong.localhost'
STATE = Path(os.environ['LOCALAPPDATA']) / 'Haigong' / 'sandbox-local-v2'
NGINX = """listen 8443 ssl;
server_name haigong.localhost;
ssl_certificate /etc/haigong-web-tls/site.crt;
ssl_certificate_key /etc/haigong-web-tls/site.key;
ssl_protocols TLSv1.2 TLSv1.3;
"""

# Private bytes reach only the new, empty volume over stdin, with read access for Nginx (uid 101).
WRITE = """
import json, os, ssl, sys
files = json.load(sys.stdin)
if set(files) != {'site.crt', 'site.key', 'listen.conf'} or os.listdir('/tls'):
    raise SystemExit(20)
for name, value in files.items():
    fd = os.open('/tls/' + name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o400)
    with os.fdopen(fd, 'wb') as f:
        f.write(value.encode('ascii'))
        f.flush()
        os.fsync(fd)
        os.fchown(fd, 101, 101)
os.chmod('/tls', 0o700)
os.chown('/tls', 101, 101)
"""
CHECK = """
import os, ssl, stat
for name in ('site.key', 'site.crt', 'listen.conf'):
    item = os.stat('/tls/' + name)
    if (item.st_uid, stat.S_IMODE(item.st_mode)) != (101, 0o400):
        raise SystemExit(21)
ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain('/tls/site.crt', '/tls/site.key')
"""


def issue():
    now = datetime.now(UTC)
    public = serialization.Encoding.PEM
    ca_key = ec.generate_private_key(ec.SECP256R1())
    server_key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Haigong Local HTTPS ' + uuid4().hex[:12])])
    host = x509.DNSName(HOST)
    eku = x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH])

    def builder(key, days):
        return (
            x509.CertificateBuilder().public_key(key.public_key()).serial_number(x509.random_serial_number())
            .issuer_name(name).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=days))
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(eku, critical=False)
        )

    # A single DNS name, no subordinate CA. Never serialize the signing key.
    ca = (
        builder(ca_key, 366).subject_name(name)
        .add_extension(x509.BasicConstraints(True, 0), critical=True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
        .add_extension(x509.NameConstraints([host], None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    server = (
        builder(server_key, 365).subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)]))
        .add_extension(x509.SubjectAlternativeName([host]), critical=False)
        .add_extension(x509.BasicConstraints(False, None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    server.verify_directly_issued_by(ca)
    bundle = {
        'listen.conf': NGINX,
        'site.crt': server.public_bytes(public).decode('ascii'),
        'site.key': server_key.private_bytes(
            public, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode('ascii'),
    }
    return ca.public_bytes(serialization.Encoding.DER), server, json.dumps(bundle).encode('ascii')


def docker(*args, data=None):
    proc = subprocess.run(['docker', *args], check=False, input=data, capture_output=True, timeout=60)
    if proc.returncode:
        raise RuntimeError('Volume provisioning did not complete')
    return proc.stdout.decode().strip()


def main():
    pins = json.loads((STATE / 'code-desktop.json').read_text('utf8'))
    if os.getenv('DOCKER_HOST') or os.getenv('DOCKER_CONTEXT') or (
        not docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}').startswith('npipe://')
        or docker('info', '--format', '{{.ID}}') != pins['engine']
    ):
        raise RuntimeError('Incorrect local Docker engine')
    image = pins['ids']['business']
    if docker('image', 'inspect', '--format', '{{.Id}}', pins['images']['business']) != image:
        raise RuntimeError('Unexpected business build')
    volume = 'haigong-web-tls-' + uuid4().hex
    ca, server, payload = issue()
    docker('volume', 'create', '--label', 'io.haigong.local=web-tls', volume)
    run = ['run', '--rm', '-i', '--network=none', '--pull=never', '--read-only', '--cap-drop=ALL',
           '--security-opt=no-new-privileges']
    dest = 'type=volume,src=' + volume + ',dst=/tls,volume-nocopy'
    docker(*run, '--user=0:0', '--cap-add=CHOWN', '--mount', dest, image, 'python', '-I', '-B', '-c', WRITE,
           data=payload)
    docker(*run, '--user=101:101', '--mount', dest + ',readonly', image, 'python', '-I', '-B', '-c', CHECK)
    with (STATE / (volume + '.cer')).open('xb') as pub:
        pub.write(ca)
    print(json.dumps({'volume': volume, 'ca_sha256': hashlib.sha256(ca).hexdigest(),
                      'expires': server.not_valid_after_utc.isoformat()}))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print('HTTPS setup failed:', type(exc).__name__, file=sys.stderr)
        sys.exit(1)
