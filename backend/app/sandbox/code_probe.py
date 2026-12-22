"""Opt-in end-to-end v3 synthetic check using the regular Worker-side transport.

This is a maintenance action. It does not query user data, create a TaskRun,
call a model, use object storage or start a locally configured interpreter.
"""
import argparse
import asyncio
import json
import time
from uuid import uuid4

from app.sandbox import code_contract as c

# This constant is uploaded as a regular script blob. Never execute it here.
PROGRAM = b"""import pandas as pd
import matplotlib.pyplot as plt
data = pd.read_csv('/input/f001.csv')
values = data.groupby('group', sort=True)['value'].sum()
values.to_csv('/out/totals.csv', lineterminator='\\n')
values.to_excel('/out/totals.xlsx')
values.plot.bar()
plt.savefig('/out/chart.png', dpi=72)
"""
EXPECTED = b'group,value\nA,5\nB,4\n'


async def probe():
    from app.core.config import get_settings
    from app.modules.agents import code_client
    settings = get_settings()
    blobs = {'f001.csv': b'group,value\nA,2\nB,4\nA,3\n', 'main.py': PROGRAM}
    manifest = c.Manifest(
        protocol=3, ledger_id=settings.sandbox_code_ledger_id, org_id=uuid4(), owner_id=uuid4(),
        run_id=uuid4(), action_id=uuid4(), attempt_id=uuid4(), generation=1, approval_id=uuid4().hex,
        authorization_sha256=c.digest({'synthetic_release_check': True, 'nonce': uuid4().hex}),
        image=settings.sandbox_code_image, profile=c.digest(c.PROFILE),
        create_before=int(time.time()) + 55, snapshot=0, operation='python',
        blobs=[{'slot': slot, 'size': len(data), 'sha256': c.sha(data)} for slot, data in blobs.items()],
        outputs=['totals.csv', 'totals.xlsx', 'chart.png']).model_dump(mode='json')

    async def clock():
        return time.time()

    report = {'ok': False, 'protocol': c.PROTOCOL, 'stage': 'execute', 'closed': False}
    try:
        status, files = await code_client.execute(manifest, blobs, clock)
        report['stage'] = 'verify'
        if (status.get('phase') != 'sealed' or files.get('totals.csv') != EXPECTED
                or not files.get('chart.png', b'').startswith(b'\x89PNG\r\n\x1a\n')
                or not files.get('totals.xlsx', b'').startswith(b'PK\x03\x04')):
            return report
        receipt = c.validate_receipt(manifest, status['result'])
        if [f['metrics'].get('rows') for f in receipt['files'][:2]] != [2, 2]:
            return report
        report['stage'] = 'ack'
        if await code_client.acknowledge(manifest, receipt['sha256']):
            report.update(ok=True, stage='done', closed=True)
    except Exception:
        pass
    finally:
        if not report['closed']:
            report['closed'] = bool(await code_client.stop(manifest))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Run a synthetic v3 CSV / XLSX / PNG job on the configured code node')
    parser.add_argument('--synthetic', action='store_true', required=True)
    parser.parse_args()
    try:
        report = asyncio.run(probe())
    except Exception:
        report = {'ok': False, 'stage': 'configuration_or_connection'}
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(0 if report['ok'] else 1)
