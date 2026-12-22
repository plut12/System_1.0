"""Fixed helper run only in isolated preparation and collection containers.

The control plane sends this source as a constant, never interpolating a script,
filename or byte from a task. Both directions are length-framed over private pipes.
"""
import csv
import hashlib
import io
import json
import os
import re
import stat
import sys
import zipfile
from pathlib import Path

MIB = 1024 * 1024
UNSAFE_PREFIXES = ('=', '+', '-', '@', '＝', '＋', '－', '＠')
NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z')


def require(ok):
    if not ok:
        raise ValueError('invalid task file')


def safe_cell(value):
    if isinstance(value, str):
        text = value.lstrip('\ufeff \t\r\n')
        require(not text.startswith(UNSAFE_PREFIXES) or NUMBER.fullmatch(text))


def excel(raw, output):
    from defusedxml.ElementTree import fromstring
    from openpyxl import load_workbook

    # A workbook is an archive. Bound total decompression, entry count and
    # sensitive package parts before invoking the workbook reader.
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        require(0 < len(entries) <= 1024 and sum(x.file_size for x in entries) <= 100 * MIB)
        seen = set()
        for entry in entries:
            name = entry.filename.casefold()
            require(name not in seen and not entry.flag_bits & 1 and not name.startswith('/')
                    and '\\' not in name and '..' not in name.split('/') and entry.file_size <= 48 * MIB
                    and entry.file_size <= max(1, entry.compress_size) * 500)
            seen.add(name)
            require(not any(part in name for part in ('vbaproject', 'macrosheet', 'activex', 'externallinks',
                                                      'embeddings', 'oleobject', 'dialogsheet', 'connections.xml')))
            if output:
                require(name.endswith(('.xml', '.rels')) and name.startswith(('[content_types].xml', '_rels/', 'docprops/', 'xl/')))
            if name == '[content_types].xml':
                mime = archive.read(entry).lower()
                require(b'macroenabled' not in mime and b'vbaproject' not in mime)
            if name.endswith('.rels'):
                for rel in fromstring(archive.read(entry)):
                    target = rel.get('Target', '').lower()
                    require(rel.get('TargetMode', '').lower() != 'external'
                            and not target.startswith(('//', '\\')) and ':' not in target)
            if output and name == 'xl/workbook.xml':
                root = fromstring(archive.read(entry))
                require(not any(node.tag.rsplit('}', 1)[-1] == 'definedName' for node in root.iter()))

    book = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    try:
        require(0 < len(book.worksheets) <= 64)
        rows = cols = cells = 0
        for index, sheet in enumerate(book.worksheets):
            sheet.reset_dimensions()
            for number, row in enumerate(sheet.iter_rows(), 1):
                cells += len(row)
                require(number <= 500_000 and 0 <= len(row) <= 2048 and cells <= 3_000_000)
                if not index:
                    rows, cols = number, max(cols, len(row))
                if output:
                    for cell in row:
                        require(cell.data_type != 'f')
                        safe_cell(cell.value)
        require(rows and cols)
        return {'sheets': len(book.worksheets), 'rows': rows - 1, 'columns': cols}
    finally:
        book.close()


def metrics(slot, raw, output):
    suffix = slot.rsplit('.', 1)[-1]
    if suffix == 'xlsx':
        return excel(raw, output)
    if suffix == 'png':
        from PIL import Image
        require(raw.endswith(b'\x00\x00\x00\x00IEND\xaeB\x60\x82'))
        with Image.open(io.BytesIO(raw), formats=['PNG']) as image:
            width, height = image.size
            require(width * height <= 30_000_000 and image.n_frames == 1)
            image.verify()
        with Image.open(io.BytesIO(raw), formats=['PNG']) as image:
            image.load()
        return {'width': width, 'height': height}

    text = raw.decode('utf-8-sig')
    require('\0' not in text)
    if suffix in ('txt', 'md'):
        return {'characters': len(text)}
    require(suffix == 'csv')
    rows = cols = 0
    for row in csv.reader(io.StringIO(text, newline=''), strict=True):
        if not rows:
            cols = len(row)
        require(0 < cols <= 2048 and len(row) == cols and (rows + 1) * cols <= 3_000_000)
        if output:
            for value in row:
                safe_cell(value)
        rows += 1
    require(rows)
    return {'rows': rows - 1, 'columns': cols}


def read_exact(size):
    data = sys.stdin.buffer.read(size)
    require(len(data) == size)
    return data


def prepare(blobs):
    for kind in ('input', 'code', 'prior'):
        Path('/snapshot', kind).mkdir(mode=0o700)
    for blob in blobs:
        slot = blob['slot']
        require(re.fullmatch(r'f[0-9]{3}\.(csv|xlsx|txt|md)|m[0-9]{3}\.(csv|xlsx|txt|md|png)|main\.py', slot))
        require(0 < blob['size'] <= 20 * MIB)
        raw = read_exact(blob['size'])
        require(hashlib.sha256(raw).hexdigest() == blob['sha256'])
        if slot == 'main.py':
            require(len(raw) <= 65536 and '\0' not in raw.decode('utf-8'))
            kind = 'code'
        else:
            kind = 'input' if slot.startswith('f') else 'prior'
        path = Path('/snapshot', kind, slot)
        with path.open('xb') as stream:
            stream.write(raw)
        path.chmod(0o400)
    require(not sys.stdin.buffer.read(1))


def inspect_inputs(blobs):
    result = []
    for blob in blobs:
        slot = blob['slot']
        if slot != 'main.py':
            path = Path('/input' if slot.startswith('f') else '/prior', slot)
            raw = path.read_bytes()
            require(len(raw) == blob['size'] and hashlib.sha256(raw).hexdigest() == blob['sha256'])
            result.append({'slot': slot, 'metrics': metrics(slot, raw, False)})
    return result


def collect(names):
    require(len(names) <= 10 and set(os.listdir('/out')) == set(names))
    total, files, contents = 0, [], []
    for name in names:
        require(re.fullmatch(r'[a-zA-Z0-9_-]{1,64}\.(?:csv|xlsx|txt|md|png)', name))
        path = Path('/out', name)
        info = path.lstat()
        total += info.st_size
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 20 * MIB and total <= 50 * MIB)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
            opened = os.fstat(source.fileno())
            require(os.path.samestat(info, opened) and stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1)
            raw = source.read(info.st_size + 1)
            require(len(raw) == info.st_size)
        files.append({'slot': name, 'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
                      'metrics': metrics(name, raw, True)})
        contents.append(raw)
    return files, contents


def main():
    op = sys.argv[1]
    size = int.from_bytes(read_exact(4), 'big')
    require(0 < size <= 16384)
    items = json.loads(read_exact(size))
    if op == 'prepare':
        prepare(items)
        return
    require(not sys.stdin.buffer.read(1))
    if op == 'inspect':
        entries, contents = inspect_inputs(items), []
    else:
        require(op == 'collect')
        entries, contents = collect(items)
    encoded = json.dumps(entries, separators=(',', ':')).encode()
    require(len(encoded) <= 16384)
    sys.stdout.buffer.write(len(encoded).to_bytes(4, 'big') + encoded)
    for payload in contents:
        sys.stdout.buffer.write(payload)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit(65) from None
