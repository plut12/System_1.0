"""Restore numeric PDF table rows from the coordinates of an existing source range."""
import re
from dataclasses import dataclass
from unicodedata import normalize


NUMBER = re.compile(r'(?:[+−-]?\d[\d,.]*%?|[—–-])\Z')
ALL_COLUMNS = re.compile(r'全部|所有|完整(?:表|列)|全列|\ball (?:the )?(?:columns|metrics)\b', re.I)


@dataclass(frozen=True)
class Cell:
    start: int
    end: int
    x: float
    right: float
    y: float
    text: str


@dataclass(frozen=True)
class FormattedTable:
    text: str
    row_count: int
    sections: tuple[str, ...]


def load_layouts(raw, passages):
    import pymupdf

    try:
        with pymupdf.open(stream=raw, filetype='pdf') as pdf:
            return {p['page']: page_cells(pdf[p['page'] - 1], p['text']) for p in passages}
    except (pymupdf.FileDataError, RuntimeError, IndexError):
        return {}


def page_cells(page, text):
    import pymupdf

    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    cells, cursor = [], 0
    for block in page.get_text('dict', flags=flags)['blocks']:
        for line in block.get('lines', []):
            value = ''.join(span['text'] for span in line['spans']).strip()
            if not value:
                continue
            start = text.find(value, cursor)
            if start < 0 or text[cursor:start].strip():
                return []
            cursor = start + len(value)
            left, top, right, bottom = line['bbox']
            cells.append(Cell(start, cursor, left, right, (top + bottom) / 2, value))
    return cells if not text[cursor:].strip() else []


def _visual_rows(cells):
    rows = []
    for cell in sorted(cells, key=lambda item: item.y):
        if not rows or cell.y - rows[-1][0].y > 3:
            rows.append([])
        rows[-1].append(cell)
    return [sorted(row, key=lambda item: item.x) for row in rows]


def _numeric_row(row):
    return len(row) >= 4 and not NUMBER.fullmatch(row[0].text) and all(NUMBER.fullmatch(c.text) for c in row[1:])


def _same_grid(row, grid):
    return len(row) == len(grid) and all(abs(cell.right - edge) <= 5 for cell, edge in zip(row[1:], grid[1:]))


def _group_metrics(metric_row, names):
    centers = [(cell.x + cell.right) / 2 for cell in metric_row[1:]]
    names = [cell for cell in names if cell.right >= centers[0]]
    if not 1 < len(names) <= len(centers) <= 32:
        return {}
    # Match centered dataset headings to contiguous metric spans, including merged headings.
    layouts = {0: (0.0, [])}
    for name in names:
        center = (name.x + name.right) / 2
        next_layouts = {}
        for start, (cost, spans) in layouts.items():
            for end in range(start + 1, len(centers) + 1):
                distance = abs(center - (centers[start] + centers[end - 1]) / 2)
                if distance <= 8 and (end not in next_layouts or cost + distance < next_layouts[end][0]):
                    next_layouts[end] = (cost + distance, [*spans, (start, end, name.text)])
        layouts = next_layouts
    if len(centers) not in layouts:
        return {}
    return {column + 1: name for start, end, name in layouts[len(centers)][1]
            for column in range(start, end)}


def _requested_columns(metrics, question):
    query = re.sub(r'\s*([()])\s*', r'\1', normalize('NFKC', question).casefold())
    if ALL_COLUMNS.search(query):
        return range(len(metrics))
    selected = [index for index, label in enumerate(metrics[1:], 1)
                if re.fullmatch(r'.+\s+\([^)]+\)', label)
                and re.search(r'(?<![a-z0-9_])' + re.escape(label.lower().replace(' (', '(')), query)]
    return [0, *selected] if len(selected) >= 2 else range(len(metrics))


def format_table(cells, start, end, *, question=''):
    """Format a stable numeric grid. Use only cells contained in the cited original range."""
    rows = _visual_rows(cell for cell in cells if start <= cell.start and cell.end <= end)
    first = next((idx for idx, row in enumerate(rows) if _numeric_row(row)), None)
    if first is None:
        return None
    grid = [cell.right for cell in rows[first]]
    data = []
    for index, row in enumerate(rows[first:], first):
        if _numeric_row(row):
            if not _same_grid(row, grid) or (data and row[0].y - rows[data[-1]][0].y > 35):
                break
            data.append(index)
    if len(data) < 2:
        return None
    metric_index = next((idx for idx in range(first - 1, -1, -1)
                         if _same_grid(rows[idx], grid)), None)
    if metric_index is None or rows[first][0].y - rows[metric_index][0].y > 40:
        return None
    metrics = [cell.text for cell in rows[metric_index]]
    if metric_index and rows[metric_index][0].y - rows[metric_index - 1][0].y <= 15:
        names = _group_metrics(rows[metric_index], rows[metric_index - 1])
        for column, name in names.items():
            metrics[column] = f'{name} {metrics[column]}'
    values = [metrics, ['---'] * len(grid)]
    sections = []
    records = set(data)
    for index in range(metric_index + 1, data[-1] + 1):
        row = rows[index]
        if index in records:
            values.append([cell.text for cell in row])
        elif len(row) == 1 and rows[first][0].x - 5 <= row[0].x and row[0].right <= grid[-1] + 5:
            # Keep the original position of section labels without assigning rows to a class ourselves.
            sections.append(row[0].text)
            values.append([row[0].text, *([''] * (len(grid) - 1))])
    columns = _requested_columns(metrics, question)
    text = '\n'.join('|'.join(row[column].replace('|', r'\|') for column in columns) for row in values)
    return FormattedTable(text, len(data), tuple(sections))
