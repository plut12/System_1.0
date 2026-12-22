"""Audited image entry point for the CSV statistics pilot. Uses only the standard library."""
import csv
import io
import re
import signal
import sys
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext

HEADER = ['column', 'rows', 'missing', 'numeric', 'min', 'max', 'mean']
MAX_ROWS = 100_000
MAX_COLUMNS = 128
NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?\Z')
DECIMAL_SYNTAX = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z')
SCALE = 427
PRECISION = 128


def exact_units(number):
    if not number:
        return 0
    sign, digits, exponent = number.as_tuple()
    coefficient = int(''.join(map(str, digits)))
    return (-coefficient if sign else coefficient) * 10 ** (exponent + SCALE)


def numeric_text(number):
    if number is None:
        return ''
    if not number:
        return '0'
    sign, digits, exponent = number.as_tuple()
    while len(digits) > 1 and digits[-1] == 0:
        digits, exponent = digits[:-1], exponent + 1
    compact = Decimal((sign, digits, exponent))
    text = str(compact)
    if exponent > 0 and len(digits) + exponent <= PRECISION:
        return format(compact, 'f')
    return text


def calculate(source) -> bytes:
    reader = csv.reader(source, strict=True)
    header = next(reader, None)
    if not header or len(header) > MAX_COLUMNS:
        raise ValueError('invalid header')
    columns = [[0, 0, None, None, 0] for _ in header]
    rows = 0
    with localcontext(Context(prec=PRECISION, rounding=ROUND_HALF_EVEN)):
        for rows, row in enumerate(reader, 1):
            if rows > MAX_ROWS or len(row) != len(columns):
                raise ValueError('csv shape exceeds contract')
            for stats, cell in zip(columns, row):
                value = cell.strip()
                if not value:
                    stats[0] += 1
                elif DECIMAL_SYNTAX.fullmatch(value):
                    if len(value) > 128 or not NUMBER.fullmatch(value):
                        raise ValueError('numeric literal exceeds contract')
                    number = Decimal(value)
                    if number and not -300 <= number.adjusted() <= 300:
                        raise ValueError('numeric exponent exceeds contract')
                    stats[1] += 1
                    stats[2] = number if stats[2] is None else min(number, stats[2])
                    stats[3] = number if stats[3] is None else max(number, stats[3])
                    stats[4] += exact_units(number)
        output = io.StringIO(newline='')
        writer = csv.writer(output, lineterminator='\n')
        writer.writerow(HEADER)
        for column, (missing, numeric, low, high, total) in enumerate(columns, 1):
            mean = Decimal(f'{total}e-{SCALE}') / numeric if numeric else None
            writer.writerow([column, rows, missing, numeric, numeric_text(low), numeric_text(high), numeric_text(mean)])
    return output.getvalue().encode('utf-8')


if __name__ == '__main__':
    signal.alarm(30)
    with open('/input/source.csv', encoding='utf-8-sig', newline='') as source:
        result = calculate(source)
    sys.stdout.buffer.write(len(result).to_bytes(4, 'big') + result)
