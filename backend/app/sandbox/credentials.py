"""Shared settings for the standalone Runner and the business client. No app imports."""
import os
import stat
from pathlib import Path


def is_production() -> bool:
    value = os.environ.get('SANDBOX_PRODUCTION', '').strip().lower()
    if value not in ('', '0', 'false', 'off', 'no', '1', 'true', 'on', 'yes'):
        raise RuntimeError('Invalid SANDBOX_PRODUCTION')
    return (os.environ.get('ENVIRONMENT', '').strip().lower() in {'production', 'prod'}
            or value in ('1', 'true', 'on', 'yes'))


def require_private_file(path: str) -> None:
    """Secrets must be service-owned files. Windows ACLs are managed externally."""
    source = Path(path)
    if not source.is_absolute():
        raise RuntimeError('Credential file must have an absolute path')
    try:
        info = source.lstat()
    except OSError:
        raise RuntimeError('Credential file unavailable') from None
    if (not stat.S_ISREG(info.st_mode) or not info.st_size
            or os.name == 'posix' and (info.st_uid != os.geteuid() or info.st_mode & 0o077)):
        raise RuntimeError('Credential file must be private to the service account')


def service_token(value: str, path: str, *, production: bool) -> str:
    if path:
        if value:
            raise RuntimeError('Configure a single Runner credential source')
        require_private_file(path)
        try:
            with open(path, encoding='ascii') as stream:
                value = stream.read(1027).rstrip('\r\n')
        except (OSError, UnicodeError):
            raise RuntimeError('Runner credential unreadable') from None
    elif production:
        raise RuntimeError('Production requires SANDBOX_RUNNER_TOKEN_FILE')
    if not (32 <= len(value) <= 1024 and value.isascii() and value.isprintable() and ' ' not in value):
        raise RuntimeError('Invalid Runner credential')
    return value


def runner_token() -> str:
    return service_token(os.environ.get('SANDBOX_RUNNER_TOKEN', ''),
                         os.environ.get('SANDBOX_RUNNER_TOKEN_FILE', ''), production=is_production())
