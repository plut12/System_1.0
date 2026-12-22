"""Production checks for the maintenance process. No write operation unless 'probe' is selected."""
import argparse
import asyncio
import json
import sys

from app.sandbox import contract as c


def check_config(settings, execution):
    return {
        'production': settings.cookie_secure and (settings.environment.strip().lower() in {'production', 'prod'}
            or (settings.environment == 'desktop' and settings.sandbox_production and bool(settings.sandbox_code_desktop_engine))),
        'runner_config': execution.configured(),
        'scope_consistent': not settings.sandbox_allow_devices or settings.sandbox_allow_projects,
        'image_and_ledger_pinned': bool(c.IMAGE.fullmatch(settings.sandbox_runner_image)
                                        and settings.sandbox_runner_ledger_id),
        'private_credential_files': bool(settings.sandbox_runner_token_file
                                         and not settings.sandbox_runner_token
                                         and settings.sandbox_runner_client_key),
    }


async def check_runner(execution):
    """Use the same DB clock, TLS trust, image and ledger check as task dispatch."""
    from app.integrations.models import ModelCallError
    checks = {'health_and_db_clock': False, 'ready': False}
    metrics = {}
    reason = 'connection_failed'
    try:
        async with execution.client() as http:
            await execution.negotiate(http)
            checks['health_and_db_clock'] = True
            reason = 'invalid_readiness'
            response = await http.get('/ready', timeout=15)
            data = response.json()
            if data['reason'] in ('capacity', 'recovery', 'node_unavailable', 'ready'):
                reason = data['reason']
            for section, names in (('capacity', ('running', 'max_running', 'active', 'max_active', 'state_free_bytes')),
                                   ('backlog', ('stopping', 'unknown', 'sealed'))):
                for key in names:
                    value = data[section][key]
                    if type(value) is int and value >= 0:
                        metrics[key] = value
            checks['ready'] = (response.status_code == 200 and data['protocol'] == c.PROTOCOL
                               and data['ready'] is True and reason == 'ready' and len(metrics) == 8
                               and metrics['unknown'] == 0 and metrics['running'] < metrics['max_running']
                               and metrics['active'] < metrics['max_active'])
    except ModelCallError as error:
        reason = (error.details or {}).get('runner_check', 'connection_failed')
    except Exception:
        # No exception, connection string, response body or credential is safe to log.
        pass
    return {'ok': all(checks.values()), 'checks': checks, 'reason': reason, 'metrics': metrics}


async def inspect(command, jobs=1, concurrency=1, boundary=False):
    from app.core.config import get_settings
    from app.modules.agents import sandbox_execution as execution

    settings = get_settings()
    checks = check_config(settings, execution)
    report = {'ok': False, 'config': checks, 'protocol': c.PROTOCOL, 'profile': c.digest(c.PROFILE),
              'gates': {'accept_new': execution.accepting(), 'projects': settings.sandbox_allow_projects,
                        'devices': settings.sandbox_allow_devices}}
    if command in ('check', 'database'):
        from app.sandbox.db_check import check_database
        report['database'] = await asyncio.to_thread(check_database)
        if command == 'database':
            report['ok'] = report['database']['ok']
            return report
    if not all(checks.values()):
        return report
    report['runner'] = await check_runner(execution)
    if not report['runner']['ok'] or not report.get('database', {'ok': True})['ok']:
        return report
    if command == 'probe':
        from app.sandbox.probe import run_probe
        report['probe'] = await run_probe(jobs, concurrency, boundary=boundary)
        if not report['probe']['ok']:
            return report
    report['ok'] = True
    return report


def main():
    parser = argparse.ArgumentParser(description='CSV production readiness. Only probe creates synthetic attempts.')
    actions = parser.add_subparsers(dest='command', required=True)
    for name in ('check', 'database', 'runner'):
        actions.add_parser(name)
    probe = actions.add_parser('probe')
    probe.add_argument('--jobs', type=int, choices=range(1, 33), default=1)
    probe.add_argument('--concurrency', type=int, choices=range(1, 9), default=1)
    probe.add_argument('--boundary', action='store_true', help='Each request uses 10 MiB and 100,000 rows')
    args = parser.parse_args()
    try:
        report = asyncio.run(inspect(args.command, getattr(args, 'jobs', 1), getattr(args, 'concurrency', 1),
                                     getattr(args, 'boundary', False)))
    except Exception:
        report = {'ok': False, 'reason': 'configuration_or_startup_failed'}
    print(json.dumps(report, sort_keys=True))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
