"""Install the same pinned Linux amd64 lark-cli on Linux and Windows Docker Desktop."""
import argparse
import hashlib
import io
import os
import sys
import tarfile
from http.client import HTTPException
from pathlib import Path
from urllib.request import urlopen

VERSION = '1.0.100'
URL = f'https://github.com/larksuite/cli/releases/download/v{VERSION}/lark-cli-{VERSION}-linux-amd64.tar.gz'
ARCHIVE_SHA256 = 'cd7363f731c9e5dd2becd909837922cffea8aad229d581a84eb13c6aa0ce6808'
BINARY_SHA256 = 'd9ac68ef91f81548e37481b42d9703376a7f0c89a50f00ef45f2d4307637db49'
TARGET = Path(__file__).resolve().parents[1] / 'backend/.lark-cli/bin/lark-cli'


def unpack(data):
    if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256:
        raise ValueError('Unexpected lark-cli archive digest')
    # Never extract filenames, links, scripts or permissions from the tarball.
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as release:
        member = release.getmember('lark-cli')
        if not member.isfile():
            raise ValueError('Expected a regular lark-cli file')
        binary = release.extractfile(member).read()
    if hashlib.sha256(binary).hexdigest() != BINARY_SHA256:
        raise ValueError('Unexpected lark-cli binary digest')
    return binary


def verify(path):
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError('Unsafe lark-cli path')
    with path.open('rb') as source:
        if hashlib.file_digest(source, 'sha256').hexdigest() != BINARY_SHA256:
            raise ValueError('Unexpected lark-cli binary digest')
    if os.name != 'nt' and not os.access(path, os.X_OK):
        raise ValueError('lark-cli is not executable')


def install(*, check=False, archive=None):
    if check or TARGET.exists() or TARGET.is_symlink():
        verify(TARGET)
        return
    if TARGET.resolve() != TARGET:
        raise ValueError('Unsafe lark-cli path')
    with archive.open('rb') if archive else urlopen(URL, timeout=90) as source:
        binary = unpack(source.read(16 * 1024 * 1024))
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    if TARGET.parent.resolve(strict=True) != TARGET.parent:
        raise ValueError('Unsafe lark-cli directory')
    # Exclusive creation also protects a file installed by a concurrent process.
    with TARGET.open('xb') as dest:
        dest.write(binary)
        if os.name != 'nt':
            os.fchmod(dest.fileno(), 0o555)
    verify(TARGET)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='verify the existing binary offline')
    mode.add_argument('--archive', type=Path, help='install from the official tar.gz offline')
    try:
        install(**vars(parser.parse_args()))
    except (OSError, HTTPException, tarfile.TarError, KeyError, ValueError, RuntimeError):
        # Do not print signed redirect URLs or filesystem paths from exceptions.
        print('lark-cli verification or installation failed. Existing files were not replaced.', file=sys.stderr)
        return 1
    print(f'Verified lark-cli {VERSION} linux-amd64, SHA-256 {BINARY_SHA256}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
