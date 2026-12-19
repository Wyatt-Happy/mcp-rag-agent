"""Infer ledger headings without changing the values or coordinates in the source."""
import re
import unicodedata

from .xlsx_structure import cell_coordinate


_LABEL = re.compile(r'名称|项目|单位|日期|数量|类型|序号|编号|类别|标识|记录号|时间|地区|地点|站点|区域|位置|规格|状态|对象|实际|计划|备注|批次|年份|指标|时长|次数|累计|均值|平均|上限|下限|比率|比例|小时|分钟|天数|总量|现场|实测|件数|样本|姓名|^id$|\([^)]{1,15}\)')
_NUMBER = re.compile(r'[+\-−]?\d[\d,.]*(?:[%％°℃]|[a-z]+|[\u4e00-\u9fff]{1,3})?')


def _norm(value):
    return unicodedata.normalize('NFKC', value).strip().lower()


def attach_headers(cells, rectangles):
    """Only for sheets without declared tables. Refuse ambiguous/distant layout.

    Rectangles and cell coordinates are 1-based and inclusive.  Only look at
    a bounded prefix for the heading; never expand a sparse sheet to its used range.
    """
    first_rows = {}
    for cell in cells:
        col, row = cell_coordinate(cell.locator['cell'])
        if row > 64 or col > 256:
            continue
        if cell.table_data.get('row_hidden') or cell.table_data.get('column_hidden'):
            continue
        if cell.table_data.get('value_status') != 'literal':
            continue
        val = _norm(cell.text)
        if val:
            first_rows.setdefault(row, {})[col] = (val, cell)
    order = sorted(first_rows)
    choices = []
    for pos, row in enumerate(order[:14]):
        values = first_rows[row]
        if len(values) < 2 or sum(bool(_NUMBER.fullmatch(v)) for v, _ in values.values()) > .35 * len(values):
            continue
        future = [first_rows[r] for r in order[pos+1:pos+5] if len(first_rows[r]) >= max(2, len(values)-2)]
        if not future:
            continue
        transition = sum(not _NUMBER.fullmatch(v) and any(c in rr and _NUMBER.fullmatch(rr[c][0]) for rr in future)
                         for c, (v, _) in values.items())
        labels = sum(bool(_LABEL.search(v)) for v, _ in values.values())
        if not (labels or transition):
            continue
        choices.append((2*min(4, transition) + 1.1*min(5, labels) + .4*min(7, len(values)) - .55*pos, -row))
    if not choices:
        return
    lo = hi = -max(choices)[1]
    near = [(a, t, b, u) for a, t, b, u in rectangles if t <= hi+12 and a <= 256]

    def grouped(r):
        upper, lower = first_rows.get(r, {}), first_rows.get(r+1, {})
        if len(upper) < 2 or len(lower) < 2 or any(_NUMBER.fullmatch(v) for v, _ in lower.values()):
            return False
        return any(t == u == r and b > a and sum(a <= c <= b for c in lower) >= 2
                   and any(c < a or c > b for c in upper)
                   and (a in upper or any(top == r < end and left in upper for left, top, _, end in near))
                   for a, t, b, u in near)

    while grouped(lo-1):
        lo -= 1
    while grouped(hi):
        hi += 1
    header_cells = [cell for r in range(lo, hi+1) for _, (_, cell) in sorted(first_rows[r].items())]
    # Bound per-chunk lineage and the header context presented to the model.
    if len(header_cells) > 128 or sum(len(c.text) for c in header_cells) > 4096:
        return
    paths = {}
    for cell in header_cells:
        col, row = cell_coordinate(cell.locator['cell'])
        bounds = [(a, b) for a, t, b, u in near if a == col and t == row and u <= hi]
        if len(bounds) > 1:
            return
        last = bounds[0][1] if bounds else col
        if last > 256:
            return
        for index in range(col, last+1):
            paths.setdefault(index, []).append(cell.locator['cell'])
    shared = {
        'headers': [[cell.text for _, (_, cell) in sorted(first_rows[r].items())] for r in range(lo, hi+1)],
        'header_cell_refs': [[cell.locator['cell'] for _, (_, cell) in sorted(first_rows[r].items())] for r in range(lo, hi+1)],
        'header_cells': [{'sheet': c.locator['sheet'], 'cell': c.locator['cell'], 'value': c.text,
                          **({'merged_range': c.locator['merged_range']} if c.locator.get('merged_range') else {})}
                         for c in header_cells],
        # Column provenance also exists for blank cells, without manufacturing a value for them.
        'column_header_refs': {str(col): refs for col, refs in paths.items()},
        'header_status': 'inferred',
    }
    for cell in cells:
        col, row = cell_coordinate(cell.locator['cell'])
        if row > hi:
            cell.table_data.update(shared)
            if col in paths:
                cell.table_data['header_refs'] = paths[col]
