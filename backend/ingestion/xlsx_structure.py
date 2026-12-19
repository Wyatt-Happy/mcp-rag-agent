"""Read source style metadata; never evaluate formulas or render number formats."""
from __future__ import annotations

import hashlib
import posixpath
import re
import xml.etree.ElementTree as ET

from .safety import reject_unsafe_xml


def _unsigned(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,10}', value) or int(value) > 4294967295:
        raise ValueError('invalid_xlsx_package')
    return int(value)


def load_cell_styles(archive):
    if 'xl/styles.xml' not in archive.namelist():
        return None
    data = archive.read('xl/styles.xml')
    reject_unsafe_xml(data)
    root = ET.fromstring(data)
    formats = {}
    for node in root.findall('./{*}numFmts/{*}numFmt'):
        identity = _unsigned(node.get('numFmtId'))
        code = node.get('formatCode')
        if identity in formats or not isinstance(code, str) or not code:
            raise ValueError('invalid_xlsx_package')
        formats[identity] = code
    return {'formats': formats, 'cells': root.findall('./{*}cellXfs/{*}xf'),
            'bases': root.findall('./{*}cellStyleXfs/{*}xf'),
            'source_sha256': hashlib.sha256(data).hexdigest()}


def cell_number_format(raw_style, styles):
    index = _unsigned(raw_style) if raw_style is not None else 0
    record = {'style_index': index, 'num_fmt_id': None, 'format_code': None,
              'base_num_fmt_id': None, 'base_format_code': None,
              'apply_number_format': None, 'status': 'unresolved',
              'source_part': 'xl/styles.xml' if styles is not None else None,
              'source_sha256': styles['source_sha256'] if styles is not None else None,
              'value_representation': 'raw_xml', 'display_value': None}
    if styles is None:
        if index == 0:
            record.update(num_fmt_id=0, format_code='General', status='general')
        return record
    if index >= len(styles['cells']):
        return record
    node = styles['cells'][index]
    identity = _unsigned(node.get('numFmtId', '0'))
    code = styles['formats'].get(identity, 'General' if identity == 0 else None)
    apply = node.get('applyNumberFormat')
    if apply not in {None, '0', '1', 'true', 'false'}:
        raise ValueError('invalid_xlsx_package')
    record.update(num_fmt_id=identity, format_code=code, apply_number_format=apply)
    base = 0
    if node.get('xfId') is not None:
        base_index = _unsigned(node.get('xfId'))
        if base_index >= len(styles['bases']):
            return record
        base = _unsigned(styles['bases'][base_index].get('numFmtId', '0'))
        record.update(base_num_fmt_id=base,
                      base_format_code=styles['formats'].get(base, 'General' if base == 0 else None))
    # Preserve both declarations when inheritance/apply semantics matter.
    # A non-General numeric display must be reviewed, never silently converted.
    record['status'] = 'general' if identity == base == 0 and code == 'General' and styles['formats'].get(base, 'General') == 'General' else 'unverified'
    if identity >= 164 and code is None or base >= 164 and styles['formats'].get(base) is None:
        record['status'] = 'unresolved'
    return record


def string_value(element):
    if element is None:
        return ''
    return ''.join(node.text or '' for child in element
                   for node in ([child] if child.tag.rsplit('}', 1)[-1] == 't'
                                else child.findall('./{*}t') if child.tag.rsplit('}', 1)[-1] == 'r' else []))


def package_target(target, source_part='xl/workbook.xml'):
    if not isinstance(target, str) or not target or any(character in target for character in ('\\', ':', '?', '#', '%', '\x00')):
        return ''
    if target.startswith('//'):
        return ''
    normalized = posixpath.normpath(target.lstrip('/') if target.startswith('/')
                                   else posixpath.join(posixpath.dirname(source_part), target))
    return normalized if normalized.startswith('xl/') and normalized != 'xl/' else ''


def cell_coordinate(address):
    match = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})', address or '')
    if match is None:
        raise ValueError('invalid_xlsx_package')
    column = 0
    for character in match.group(1):
        column = column * 26 + ord(character) - ord('A') + 1
    row = int(match.group(2))
    if column > 16384 or row > 1048576:
        raise ValueError('invalid_xlsx_package')
    return column, row


def cell_range(reference):
    parts = (reference or '').split(':')
    if len(parts) not in {1, 2}:
        raise ValueError('invalid_xlsx_package')
    left, top = cell_coordinate(parts[0])
    right, bottom = cell_coordinate(parts[-1])
    if left > right or top > bottom:
        raise ValueError('invalid_xlsx_package')
    return left, top, right, bottom


def load_relationships(archive, part):
    if part not in archive.namelist():
        return {}
    data = archive.read(part)
    reject_unsafe_xml(data)
    relationships = {}
    for node in ET.fromstring(data):
        identity = node.get('Id')
        if not identity or identity in relationships or not node.get('Target'):
            raise ValueError('invalid_xlsx_package')
        relationships[identity] = dict(node.attrib)
    return relationships


def load_sheet_tables(archive, source_part, root):
    references = root.findall('./{*}tableParts/{*}tablePart')
    if not references:
        return []
    relationship_part = posixpath.join(posixpath.dirname(source_part), '_rels', posixpath.basename(source_part) + '.rels')
    relationships = load_relationships(archive, relationship_part)
    tables = []
    seen = set()
    for reference in references:
        identity = next((value for key, value in reference.attrib.items() if key.rsplit('}', 1)[-1] == 'id'), None)
        relationship = relationships.get(identity, {})
        part = package_target(relationship.get('Target'), source_part)
        if relationship.get('TargetMode', 'Internal') != 'Internal' or not part or part in seen or part not in archive.namelist():
            raise ValueError('invalid_xlsx_package')
        seen.add(part)
        data = archive.read(part)
        reject_unsafe_xml(data)
        table = ET.fromstring(data)
        if table.tag.rsplit('}', 1)[-1] != 'table':
            raise ValueError('invalid_xlsx_package')
        bounds = cell_range(table.get('ref'))
        header_count = _unsigned(table.get('headerRowCount', '1'))
        totals_count = _unsigned(table.get('totalsRowCount', '0'))
        if header_count + totals_count > bounds[3] - bounds[1] + 1:
            raise ValueError('invalid_xlsx_package')
        columns = [dict(node.attrib) for node in table.findall('./{*}tableColumns/{*}tableColumn')]
        column_group = table.find('./{*}tableColumns')
        if (len(columns) != bounds[2] - bounds[0] + 1 or column_group is None
                or _unsigned(column_group.get('count', str(len(columns)))) != len(columns)
                or any(not column.get('name') for column in columns)
                or len({_unsigned(column.get('id')) for column in columns}) != len(columns)):
            raise ValueError('invalid_xlsx_package')
        for previous in tables:
            old = previous['bounds']
            if not (bounds[2] < old[0] or old[2] < bounds[0] or bounds[3] < old[1] or old[3] < bounds[1]):
                raise ValueError('invalid_xlsx_package')
        tables.append({'source_part': part, 'source_sha256': hashlib.sha256(data).hexdigest(),
            'id': _unsigned(table.get('id')), 'name': table.get('name'), 'display_name': table.get('displayName'),
            'ref': table.get('ref'), 'bounds': list(bounds), 'header_row_count': header_count,
            'totals_row_count': totals_count, 'columns': columns,
            'format_declarations': {key: value for key, value in table.attrib.items() if key.endswith('DxfId') or key.endswith('CellStyle')}})
    if len({table['id'] for table in tables}) != len(tables):
        raise ValueError('invalid_xlsx_package')
    return tables
