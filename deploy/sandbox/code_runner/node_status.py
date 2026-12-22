"""Probe the private node over mTLS. This only exposes its non-secret ledger ID."""
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import sys
from uuid import UUID


def main():
    desktop = os.environ.get('ENVIRONMENT') == 'desktop'
    if desktop != bool(os.environ.get('SANDBOX_CODE_DESKTOP_ENGINE')) or (desktop and os.environ.get('SANDBOX_PRODUCTION') != 'true'):
        return 1
    root = Path('/run/haigong-code')
    peer = os.environ['RUNNER_HEALTH_SERVER_NAME']
    token = Path(os.environ['SANDBOX_RUNNER_TOKEN_FILE']).read_text('ascii').rstrip('\r\n')
    ctx = ssl.create_default_context(cafile=root / 'server-ca.pem')
    ctx.load_cert_chain(root / 'health-client.pem', root / 'health-client.key')
    for endpoint in ('/v3/health', '/v3/ready'):
        with socket.create_connection(('127.0.0.1', 18186), timeout=5) as conn, ctx.wrap_socket(conn, server_hostname=peer) as tls:
            client = http.client.HTTPConnection(peer, 18186, timeout=10)
            client.sock = tls
            client.request('GET', endpoint, headers={'Authorization': 'Bearer ' + token})
            response = client.getresponse()
            data = json.loads(response.read(4096))
            if (data['protocol'] != 3 or data['production'] is not True or data['desktop'] is not desktop
                    or data['runtime'] != ('runc' if desktop else 'runsc')):
                return 1
            if endpoint == '/v3/health':
                if response.status != 200 or data['image'] != os.environ['SANDBOX_RUNNER_IMAGE']:
                    return 1
                ledger = UUID(data['ledger_id'])
            elif not (response.status == 200 and data['ready'] is True
                      or response.status == 503 and data.get('reason') == 'capacity'):
                return 1
    if sys.argv[1:] == ['--ledger-id']:
        print(ledger)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        sys.exit(1)
