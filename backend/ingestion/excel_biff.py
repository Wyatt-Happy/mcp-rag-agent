"""Read BIFF8 workbooks in the existing ingestion child, without evaluating formulas."""
import mmap
import os
import struct

import xlrd
from xlrd.compdoc import CompDoc, CompDocError
from xlrd.formula import cellname

from .excel_headers import attach_headers
from .source_fragments import make_source_chunk, source_prefix


def _records(book, start):
    stop = book.base + book.stream_len
    data = book.mem
    while start + 4 <= stop:
        code, size = struct.unpack_from('<HH', data, start)
        start += 4
        if start + size > stop:
            break
        yield code, data[start:start+size]
        start += size
        if code == 0x000A:
            return
    raise ValueError('invalid_xls_package')


def _formula_cells(book, index):
    # xlrd exposes typed results but not whether they are formula caches.
    # Read only the coordinates from FORMULA records, never their expression.
    return {struct.unpack_from('<HH', payload) for code, payload in _records(book, book._sh_abs_posn[index])
            if code in (0x0006, 0x0206, 0x0406)}


def _extract(book, source):
    if book.biff_version != 80:
        raise ValueError('xls_version_unsupported')
    for code, payload in _records(book, book.base):
        if code == 0x0085 and len(payload) >= 6 and payload[5] in (1, 6):
            raise ValueError('xls_active_content')
    chunks, flags = [], set()
    for i in range(book.nsheets):
        sheet = book.sheet_by_index(i)
        formulas = _formula_cells(book, i)
        merges = {(r0, c0): (c0+1, r0+1, c1, r1) for r0, r1, c0, c1 in sheet.merged_cells}
        cells = []
        for r in range(sheet.nrows):
            for c, cell in enumerate(sheet.row(r)):
                cached = (r, c) in formulas
                if not cached and cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    continue
                value = cell.value
                if cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    text = 'TRUE' if value else 'FALSE'
                elif cell.ctype == xlrd.XL_CELL_ERROR:
                    text = xlrd.error_text_from_code.get(value, '#ERROR!')
                else:
                    text = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
                if not cached and not text.strip():
                    continue
                address = cellname(r, c)
                loc = {'sheet': sheet.name, 'cell': address}
                if (r, c) in merges:
                    _, _, c1, r1 = merges[r, c]
                    loc['merged_range'] = f'{address}:{cellname(r1-1, c1-1)}'
                data = {**loc, 'value': text, 'raw_value': text,
                        'data_type': {1: 's', 2: 'n', 3: 'd', 4: 'b', 5: 'e'}.get(cell.ctype, ''),
                        'value_status': ('unverified_cache' if text else 'missing_cache') if cached else 'literal'}
                if cell.ctype in (xlrd.XL_CELL_NUMBER, xlrd.XL_CELL_DATE):
                    fmt = book.xf_list[cell.xf_index].format_key
                    data['number_format'] = {'num_fmt_id': fmt, 'status': 'unverified'}
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        data['date_system'] = '1904' if book.datemode else '1900'
                for field, hidden in (('sheet_hidden', sheet.visibility), ('row_hidden', getattr(sheet.rowinfo_map.get(r), 'hidden', False)),
                                      ('column_hidden', getattr(sheet.colinfo_map.get(c), 'hidden', False))):
                    if hidden:
                        data[field] = True
                        flags.add('hidden_content')
                if cached:
                    data['cached_value'] = text or None
                    flags.add('formula_value_unverified' if text else 'formula_value_missing')
                    text = f'公式缓存（未核验）：{text}' if text else '公式（无缓存）'
                cells.append(make_source_chunk(f'{source_prefix(source)}:{sheet.name}:{address}', source, text, loc, table_data=data))
        attach_headers(cells, merges.values())
        chunks.extend(cells)
        book.unload_sheet(i)
    return chunks, flags


def parse_biff8(path, source, *, config=None):
    from .parsers import _xlsx_row_groups
    from .safety import text_risk_flags
    try:
        with open(os.devnull, 'w') as log, open(path, 'rb') as file:
            if file.read(8) != b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
                raise ValueError('invalid_xls_package')
            with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as raw:
                directory = CompDoc(raw, logfile=log)
                if any(node.name.lower() in {'_vba_project_cur', '_vba_project', 'vba', 'macros', 'objectpool',
                                            'encryptedpackage', 'encryptioninfo'} for node in directory.dirlist):
                    raise ValueError('xls_active_content')
            with xlrd.open_workbook(str(path), on_demand=True, formatting_info=True, ragged_rows=True, logfile=log) as book:
                chunks, flags = _extract(book, source)
    except (xlrd.XLRDError, CompDocError, IndexError, struct.error, UnicodeError, AssertionError) as exc:
        raise ValueError('invalid_xls_package') from exc
    rows, row_flags = _xlsx_row_groups(chunks, config or {})
    return rows, sorted(flags.union(row_flags, text_risk_flags(rows), [] if rows else ['empty_content']))
