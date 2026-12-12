"""Audited image entry point for the CSV statistics pilot. Uses only the standard library."""
import csv
import io
import re
import signal
import sys
from decimal import Context, Decimal, localcontext

HEADER = ['column', 'rows', 'missing', 'numeric', 'min', 'max', 'mean']
MAX_ROWS = 100_000
MAX_COLUMNS = 128
NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?\Z')


def calculate(source) -> bytes:
    reader = csv.reader(source, strict=True)
    header = next(reader, None)
    if not header or len(header) > MAX_COLUMNS:
        raise ValueError('invalid header')
    columns = [[0, 0, None, None, Decimal(0)] for _ in header]
    rows = 0
    with localcontext(Context(prec=34)):
        for rows, row in enumerate(reader, 1):
            if rows > MAX_ROWS or len(row) != len(columns):
                raise ValueError('csv shape exceeds contract')
            for stats, cell in zip(columns, row):
                value = cell.strip()
                if not value:
                    stats[0] += 1
                elif len(value) <= 128 and NUMBER.fullmatch(value):
                    number = Decimal(value)
                    if number and not -300 <= number.adjusted() <= 300:
                        raise ValueError('numeric exponent exceeds contract')
                    stats[1] += 1
                    stats[2] = number if stats[2] is None else min(number, stats[2])
                    stats[3] = number if stats[3] is None else max(number, stats[3])
                    stats[4] += number
        output = io.StringIO(newline='')
        writer = csv.writer(output, lineterminator='\n')
        writer.writerow(HEADER)
        for column, (missing, numeric, low, high, total) in enumerate(columns, 1):
            writer.writerow([column, rows, missing, numeric, low, high, total / numeric if numeric else None])
    return output.getvalue().encode('utf-8')


if __name__ == '__main__':
    signal.alarm(30)
    with open('/input/source.csv', encoding='utf-8-sig', newline='') as source:
        result = calculate(source)
    sys.stdout.buffer.write(len(result).to_bytes(4, 'big') + result)
