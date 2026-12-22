"""Bounded pipes for v3 container attachments. Never relay untrusted console output."""
import json
import re
import subprocess
import threading
from pathlib import Path

from app.sandbox import code_contract as c
from app.sandbox.container_io import read_exact

HELPER = Path(__file__).with_name('code_files.py').read_text(encoding='utf-8')
DIAGNOSTICS = {
    b'SyntaxError': 'CODE_SYNTAX_ERROR', b'IndentationError': 'CODE_SYNTAX_ERROR',
    b'NameError': 'CODE_NAME_ERROR', b'TypeError': 'CODE_TYPE_ERROR', b'KeyError': 'CODE_KEY_ERROR',
    b'ValueError': 'CODE_VALUE_ERROR', b'ImportError': 'CODE_IMPORT_ERROR',
    b'ModuleNotFoundError': 'CODE_IMPORT_ERROR', b'FileNotFoundError': 'CODE_FILE_ERROR',
    b'PermissionError': 'CODE_FILE_ERROR',
}


class TaskFailure(Exception):
    def __init__(self, code, line=None):
        self.code = code
        self.line = line
        super().__init__(code)


def failure(stage, stderr=b''):
    if stage != 'python':
        return TaskFailure('CODE_OUTPUT_INVALID' if stage == 'collect' else 'CODE_INPUT_INVALID')
    lines = re.findall(rb'(?m)^  File "/code/main\.py", line ([0-9]{1,5})\b', stderr)
    kinds = re.findall(rb'(?m)^([A-Za-z]{1,40}Error)(?::|$)', stderr)
    code = DIAGNOSTICS.get(kinds[-1] if kinds else b'', 'CODE_RUNTIME_ERROR')
    line = int(lines[-1]) if lines else None
    return TaskFailure(code, line if line and line <= c.SCRIPT_LIMIT else None)


def frames(items, contents=()):
    info = json.dumps(items, separators=(',', ':')).encode()
    if not 0 < len(info) <= c.METADATA_LIMIT:
        raise ValueError('metadata too large')
    return (len(info).to_bytes(4, 'big'), info, *contents)


def read_result(stream, stage):
    # Free-form Python stdout is always discarded, never parsed as a result.
    if stage in ('prepare', 'python'):
        read_limited(stream, c.STDERR_LIMIT if stage == 'python' else 0)
        return [], []
    size = int.from_bytes(read_exact(stream, 4), 'big')
    if not 0 < size <= c.METADATA_LIMIT:
        raise ValueError('invalid metadata length')
    entries = json.loads(read_exact(stream, size))
    if not isinstance(entries, list) or len(entries) > (20 if stage == 'inspect' else c.MAX_OUTPUTS):
        raise ValueError('invalid result metadata')
    contents = []
    total = 0
    if stage == 'collect':
        for entry in entries:
            size = entry['size']
            if type(size) is not int or not 0 < size <= c.FILE_LIMIT or total + size > c.OUTPUT_LIMIT:
                raise ValueError('result too large')
            raw = read_exact(stream, size)
            if c.sha(raw) != entry['sha256']:
                raise ValueError('result hash mismatch')
            contents.append(raw)
            total += size
    if stream.read(1):
        raise ValueError('unexpected trailing output')
    return entries, contents


def read_limited(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('console output exceeds budget')
    return data


def attach(command, stage, chunks, permitted, env):
    with subprocess.Popen(command, env=env, stdin=subprocess.PIPE if chunks else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        output, diagnostic = [], []
        failed = threading.Event()

        def guarded(handler):
            try:
                handler()
            except Exception:
                failed.set()

        def write():
            with process.stdin:
                for chunk in chunks:
                    process.stdin.write(chunk)

        handlers = [lambda: output.append(read_result(process.stdout, stage)),
                    lambda: diagnostic.append(read_limited(process.stderr, c.STDERR_LIMIT))]
        if chunks:
            handlers.append(write)
        threads = [threading.Thread(target=guarded, args=(fn,), daemon=True) for fn in handlers]
        for thread in threads:
            thread.start()
        try:
            while process.poll() is None and not failed.wait(.05):
                permitted()
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            for thread in threads:
                thread.join(timeout=2)
        if any(thread.is_alive() for thread in threads):
            raise RuntimeError('container attachment still active')
        if failed.is_set() or process.returncode or not output:
            raise failure(stage, diagnostic[0] if diagnostic else b'')
        return output[0]
