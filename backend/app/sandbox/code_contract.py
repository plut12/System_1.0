"""Wire format for v3. No model or file bytes are accepted in control messages."""
import re
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.sandbox.contract import CLOCK_MARGIN as CLOCK_MARGIN, digest, sha

PROTOCOL = 3
CREATE_WINDOW = 60
LEASE_SECONDS = 10
HARD_SECONDS = 60
RESULT_TTL = 3600
MIB = 1024 * 1024
INPUT_LIMIT = OUTPUT_LIMIT = 50 * MIB
FILE_LIMIT = 20 * MIB
SCRIPT_LIMIT = 64 * 1024
MAX_OUTPUTS = 10
STDERR_LIMIT = 64 * 1024
METADATA_LIMIT = 16 * 1024
# Pydantic Field(pattern=...) performs a search. Anchor both ends even when
# the same expressions also serve callers using fullmatch().
SHA = re.compile(r'\A[0-9a-f]{64}\Z')
IMAGE = re.compile(r'\Asha256:[0-9a-f]{64}\Z')
INPUT_SLOT = re.compile(r'\A(?:f[0-9]{3}\.(?:csv|xlsx|txt|md)|m[0-9]{3}\.(?:csv|xlsx|txt|md|png)|main\.py)\Z')
OUTPUT_SLOT = re.compile(r'\A[a-zA-Z0-9_-]{1,64}\.(?:csv|xlsx|txt|md|png)\Z')
METRICS = {'rows', 'columns', 'sheets', 'width', 'height', 'characters'}
PROFILE = {
    'version': PROTOCOL, 'network': 'none', 'read_only_root': True, 'cap_drop': ['ALL'],
    'no_new_privileges': True, 'entrypoint': '/usr/local/bin/python', 'argv': ['-I', '-B', '/code/main.py'],
    'user': '65534:65534', 'production_runtime': 'runsc', 'memory': 1024 * MIB,
    'nano_cpus': 10**9, 'pids': 64, 'timeout_seconds': HARD_SECONDS,
    'max_input': INPUT_LIMIT, 'max_output': OUTPUT_LIMIT, 'max_script': SCRIPT_LIMIT,
    'max_file': FILE_LIMIT, 'max_outputs': MAX_OUTPUTS, 'log_driver': 'none',
    'volumes': {'snapshot': [64, 128], 'work': [256, 4096], 'out': [64, 64]},
    'collector': 'xlsx-csv-txt-md-png-v1',
    'helper_sha256': sha(Path(__file__).with_name('code_files.py').read_text(encoding='utf-8').encode('utf-8')),
}


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Blob(Strict):
    slot: str = Field(pattern=INPUT_SLOT)
    size: int = Field(strict=True, gt=0, le=FILE_LIMIT)
    sha256: str = Field(pattern=SHA)


class Manifest(Strict):
    protocol: Literal[3]
    ledger_id: UUID
    org_id: UUID
    owner_id: UUID
    run_id: UUID
    action_id: UUID
    attempt_id: UUID
    generation: int = Field(strict=True, ge=1, le=2**31 - 1)
    approval_id: str = Field(min_length=1, max_length=128, pattern=r'^[a-zA-Z0-9_-]+$')
    authorization_sha256: str = Field(pattern=SHA)
    image: str = Field(pattern=IMAGE)
    profile: str = Field(pattern=SHA)
    create_before: int = Field(strict=True, gt=0)
    snapshot: int = Field(strict=True, ge=0, le=2**31 - 1)
    operation: Literal['inspect', 'python']
    blobs: list[Blob] = Field(min_length=1, max_length=21)
    outputs: list[str] = Field(max_length=MAX_OUTPUTS)

    @model_validator(mode='after')
    def validate_io(self):
        slots = {b.slot for b in self.blobs}
        if len(slots) != len(self.blobs) or sum(b.size for b in self.blobs if b.slot != 'main.py') > INPUT_LIMIT:
            raise ValueError('invalid input set')
        if sum(s.startswith('f') for s in slots) > 10 or sum(s.startswith('m') and s != 'main.py' for s in slots) > 10:
            raise ValueError('too many input slots')
        if any(b.slot == 'main.py' and b.size > SCRIPT_LIMIT for b in self.blobs):
            raise ValueError('script exceeds limit')
        if ('main.py' in slots) != (self.operation == 'python') or bool(self.outputs) != (self.operation == 'python'):
            raise ValueError('operation and file contract mismatch')
        if any(not OUTPUT_SLOT.fullmatch(s) for s in self.outputs) or len({s.casefold() for s in self.outputs}) != len(self.outputs):
            raise ValueError('invalid output set')
        return self

    @property
    def input_size(self):
        return sum(item.size for item in self.blobs)


class ExecutionPermit(Strict):
    ledger_id: UUID
    manifest_sha256: str = Field(pattern=SHA)
    generation: int = Field(strict=True, ge=1)
    seq: int = Field(strict=True, ge=1, le=2**63 - 1)
    not_after: float


def valid_metrics(metrics):
    return (isinstance(metrics, dict) and bool(metrics) and metrics.keys() <= METRICS
            and all(type(number) is int and 0 <= number <= 10**9 for number in metrics.values()))


def validate_receipt(manifest: dict, result: dict):
    """Check all public metadata before interpreting payloads or committing an ACK."""
    if not isinstance(result, dict) or set(result) != {'files', 'inputs', 'sha256'}:
        raise ValueError('missing result')
    files, inputs = result['files'], result['inputs']
    if (not isinstance(files, list) or not isinstance(inputs, list)
            or not all(isinstance(entry, dict) and valid_metrics(entry.get('metrics')) for entry in files + inputs)
            or any(set(entry) != {'slot', 'metrics'} for entry in inputs)
            or any(set(entry) != {'slot', 'metrics', 'size', 'sha256'}
                   or type(entry['size']) is not int or not 0 < entry['size'] <= FILE_LIMIT
                   or not isinstance(entry['sha256'], str) or not SHA.fullmatch(entry['sha256']) for entry in files)
            or sum(entry['size'] for entry in files) > OUTPUT_LIMIT
            or [entry['slot'] for entry in files] != manifest['outputs']
            or [entry['slot'] for entry in inputs] != [b['slot'] for b in manifest['blobs'] if b['slot'] != 'main.py']
            or result['sha256'] != digest({'files': files, 'inputs': inputs})):
        raise ValueError('invalid code result')
    return result
