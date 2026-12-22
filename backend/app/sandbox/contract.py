"""Shared byte protocol for the fixed CSV adapter. No application credentials are involved."""
import csv
import hashlib
import io
import json
import re
from decimal import Decimal
from pathlib import Path

from app.sandbox.csv_program import HEADER, MAX_COLUMNS, MAX_ROWS, NUMBER, PRECISION, SCALE

TOOL = 'csv_statistics'
LABEL = 'CSV 统计'
OUTPUT_NAME = '统计摘要.csv'
INPUT_LIMIT = 10 * 1024 * 1024
OUTPUT_LIMIT = 2 * 1024 * 1024
LEASE_SECONDS = 10
HARD_SECONDS = 30
RESULT_TTL = 3600
PROTOCOL = 2
STDERR_LIMIT = 64 * 1024
CREATE_WINDOW = 60
CLOCK_MARGIN = 0.25
IMAGE = re.compile(r'sha256:[0-9a-f]{64}\Z')
SHA = re.compile(r'[0-9a-f]{64}\Z')
# Hash exactly the text passed to the interpreter, independent of the host checkout's line endings.
PROGRAM = Path(__file__).with_name('csv_program.py').read_text(encoding='utf-8').encode('utf-8')
PREPARE = """import hashlib,os,signal,sys
signal.alarm(30)
size=int(sys.argv[1]); data=sys.stdin.buffer.read(size+1)
if len(data)!=size or hashlib.sha256(data).hexdigest()!=sys.argv[2]: raise SystemExit(2)
with open('/input/source.csv','xb') as out: out.write(data)
os.chmod('/input/source.csv',0o444)
"""
PROFILE = {
    'version': PROTOCOL, 'network': 'none', 'memory': 268435456, 'memory_swap': 268435456,
    'nano_cpus': 500000000, 'pids': 32, 'timeout_seconds': HARD_SECONDS,
    'max_input': INPUT_LIMIT, 'max_output': OUTPUT_LIMIT, 'stderr_limit': STDERR_LIMIT,
    'program_sha256': hashlib.sha256(PROGRAM).hexdigest(),
    'prepare_sha256': hashlib.sha256(PREPARE.encode()).hexdigest(),
    'python': '/usr/local/bin/python', 'argv': ['-I', '-B', '-c'],
    'prepare_parameters': ['input_size', 'input_sha256'], 'compute_parameters': [],
    'prepare_user': '0:0', 'compute_user': '65534:65534',
    'volume': {'target': '/input', 'prepare_rw': True, 'compute_rw': False, 'nocopy': True},
    'tmpfs': {'/work': 'rw,noexec,nosuid,nodev,size=16m'}, 'read_only_root': True,
    'privileged': False, 'tty': False, 'cap_drop': ['ALL'], 'cap_add': [],
    'no_new_privileges': True, 'seccomp': 'engine-default', 'log_driver': 'none',
    'frame': 'uint32-be-length+utf8-csv', 'encoding': 'utf-8-sig',
    'columns': MAX_COLUMNS, 'rows': MAX_ROWS, 'decimal_scale': SCALE,
    'mean_precision': PRECISION, 'rounding': 'half-even',
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest(value: dict) -> str:
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode())


def validate_result(raw: bytes) -> int:
    if not 0 < len(raw) <= OUTPUT_LIMIT:
        raise ValueError('invalid output length')
    reader = csv.reader(io.StringIO(raw.decode('utf-8')), strict=True)
    if next(reader, None) != HEADER:
        raise ValueError('invalid output header')
    count, row_count = 0, None
    for count, entry in enumerate(reader, 1):
        if len(entry) != len(HEADER) or count > MAX_COLUMNS:
            raise ValueError('invalid output shape')
        integers, values = entry[:4], entry[4:]
        if any(not re.fullmatch(r'[0-9]{1,6}', value) for value in integers):
            raise ValueError('invalid output counts')
        column, rows, missing, numeric = map(int, integers)
        row_count = rows if row_count is None else row_count
        if column != count or rows != row_count or rows > MAX_ROWS or missing + numeric > rows:
            raise ValueError('invalid output counts')
        if not numeric:
            if any(values):
                raise ValueError('unexpected numeric values')
        else:
            if any(len(value) > 160 or not NUMBER.fullmatch(value) for value in values):
                raise ValueError('invalid output numeric values')
            minimum, maximum, mean = map(Decimal, values)
            if minimum > maximum or not minimum <= mean <= maximum:
                raise ValueError('invalid output range')
            if numeric == 1 and not minimum == maximum == mean:
                raise ValueError('inconsistent single numeric value')
    if not count:
        raise ValueError('empty output')
    return count
