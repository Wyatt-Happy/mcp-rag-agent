"""Pure format adapters: no ORM, database settings or service credentials."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import replace
from pathlib import Path

from django.conf import settings

from .chunks import EvidenceChunk, _make_source_chunks, make_chunks, make_parent_child_chunks
from .source_fragments import IntakeFragment, IntakeSource, make_source_chunk, source_prefix
from .docx_numbering import paragraph_numbering, read_numbering
from .excel_headers import attach_headers
from .safety import enforce_archive_budget, office_risk_flags, reject_unsafe_xml, text_risk_flags, unicode_record
from .tokenization import PinnedTokenizer, text_size, token_chunking_record
from .xlsx_structure import (cell_coordinate, cell_range, cell_number_format, load_cell_styles,
                             load_relationships, load_sheet_tables, package_target, string_value)


def _local_name(tag):
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def _attribute(element, local_name, default=''):
    if element is None:
        return default
    for key, value in element.attrib.items():
        if _local_name(key) == local_name:
            return value
    return default


def _xml_text(element):
    return ''.join(element.itertext()).strip()


def _chunk_text(version_id, text, locator, prefix, max_chars=2000, *, overlap=0, tokenizer=None, parent_size=None):
    """切块并将定位前缀写入稳定 ID，避免不同来源互相碰撞。"""
    if parent_size is not None and (len(tokenizer(text)) if tokenizer is not None else len(text)) > max_chars:
        hierarchy = make_parent_child_chunks(version_id, text, locator, parent_size, max_chars,
            child_overlap=overlap, tokenizer=tokenizer, id_prefix=f'{version_id}:{prefix}')
        return [*hierarchy.parents, *hierarchy.children]
    pieces = _make_source_chunks(version_id, text, locator, max_chars=max_chars, overlap=overlap, tokenizer=tokenizer)
    return [make_source_chunk(
        f'{source_prefix(version_id)}:{prefix}:{index}', version_id, piece.text,
        {**dict(locator), **({"table_id": piece.table_id} if piece.table_id else {})},
        piece.parent_id, piece.content_kind, piece.source_spans,
        piece.section_path, piece.table_data, piece.context_header,
        piece.table_id)
        for index, piece in enumerate(pieces, 1)]


def _parse_text(path, version_id, *, config=None):
    text = path.read_text(encoding='utf-8')
    if type(version_id) is IntakeSource and not text.strip():
        return [], ['empty_content']
    config = config or {}
    chunks = _chunk_text(version_id, text, {'section': 'body'}, 'body',
                         max_chars=config.get('chunk_size', 2000),
                         overlap=config.get('chunk_overlap', 0), tokenizer=config.get('_tokenizer'),
                         parent_size=config.get('parent_chunk_size'))
    return chunks, (text_risk_flags(chunks) if chunks else ['empty_content'])


def _paragraph_chunk(paragraph, version_id, index, *, config=None):
    from .docx_math import paragraph_math
    config = config or {}
    text, formula_sources, findings = paragraph_math(paragraph, config.get('_docx_equations', {}))
    config.get('_docx_formula_flags', []).extend(findings)
    text = text.strip()
    if not text:
        return []
    style = _docx_property(_docx_property(paragraph, 'pPr'), 'pStyle')
    section = _attribute(style, 'val')
    locator = {'section': section or f'paragraph-{index}', 'paragraph': index}
    if formula_sources:
        locator['formula_sources'] = formula_sources
    chunks = _chunk_text(version_id, text, locator, f'p{index}',
                       max_chars=max(len(text), config.get('chunk_size', 2000)) if formula_sources else config.get('chunk_size', 2000),
                       overlap=config.get('chunk_overlap', 0), tokenizer=config.get('_tokenizer'),
                       parent_size=config.get('parent_chunk_size'))
    return [replace(chunk, content_kind='formula') if any(value.get('latex') for value in formula_sources)
            and chunk.content_kind != 'parent' else chunk for chunk in chunks]


def _docx_table_nodes(element, name):
    """Walk content wrappers, keeping nested tables and physical cells separate."""
    for child in element:
        kind = _local_name(child.tag)
        if kind == name or isinstance(name, tuple) and kind in name:
            yield child
        elif kind in {'sdt', 'sdtContent', 'customXml', 'ins', 'del'}:
            yield from _docx_table_nodes(child, name)


def _docx_property(element, name):
    return next((child for child in element if _local_name(child.tag) == name), None) if element is not None else None


def _docx_grid_value(properties, name, default):
    node = _docx_property(properties, name)
    if node is None:
        return default
    value = _attribute(node, 'val')
    if not re.fullmatch(r'[0-9]{1,9}', value) or (name == 'gridSpan' and int(value) < 1):
        raise ValueError('invalid_docx_package')
    return int(value)


def _docx_cell_text(paragraph):
    # Formatting whitespace and field instructions are not displayed text.
    return ''.join((node.text or '') if _local_name(node.tag) in {'t', 'delText'}
                   else '\t' if _local_name(node.tag) == 'tab' else '\n'
                   for node in paragraph.iter()
                   if _local_name(node.tag) in {'t', 'delText', 'tab', 'br', 'cr'})


def _docx_has_fields(element):
    return any(_local_name(node.tag) in {'instrText', 'fldChar', 'fldSimple'} for node in element.iter())


def _docx_numbering_records(paragraphs, config):
    bundle = config.get('_docx_numbering') or read_numbering(None)
    records, flags = [], []
    for index, paragraph in enumerate(paragraphs, 1):
        record = paragraph_numbering(paragraph, bundle)
        if record is None:
            continue
        records.append({'paragraph': index, 'numbering': record})
        if record['status'] != 'disabled':
            flags.append('docx_numbering_unverified' if record['status'] == 'definition_unverified' else 'docx_numbering_unresolved')
    return records, flags


def _docx_outline_level(properties):
    node = _docx_property(properties, 'outlineLvl')
    if node is None:
        return None
    value = _attribute(node, 'val')
    if not re.fullmatch(r'[0-9]', value):
        raise ValueError('docx_outline_invalid')
    return int(value)


def _docx_heading_styles(archive):
    if 'word/styles.xml' not in archive.namelist():
        return {}, 9, []
    data = archive.read('word/styles.xml')
    reject_unsafe_xml(data)
    root = ET.fromstring(data)
    styles, levels, flags, defaults = {}, {}, [], []
    properties = _docx_property(_docx_property(_docx_property(root, 'docDefaults'), 'pPrDefault'), 'pPr')
    try:
        base_level = _docx_outline_level(properties)
    except ValueError:
        base_level = 9
        flags.append('docx_outline_invalid')
    base_level = 9 if base_level is None else base_level
    for style in root:
        if _local_name(style.tag) != 'style':
            continue
        identity = _attribute(style, 'styleId')
        if not identity or identity in styles:
            raise ValueError('invalid_docx_package')
        styles[identity] = style
        if _attribute(style, 'type') == 'paragraph' and _attribute(style, 'default') in {'1', 'true', 'on'}:
            defaults.append(identity)
    for identity, style in styles.items():
        if _attribute(style, 'type') != 'paragraph':
            continue
        current, seen, level, invalid = identity, set(), None, False
        while current in styles:
            if current in seen or len(seen) >= 32:
                flags.append('docx_heading_style_unresolved')
                level = 9
                invalid = True
                break
            seen.add(current)
            ancestor = styles[current]
            if _attribute(ancestor, 'type') != 'paragraph':
                break
            try:
                level = _docx_outline_level(_docx_property(ancestor, 'pPr'))
            except ValueError:
                level = 9
                invalid = True
                flags.append('docx_outline_invalid')
            if level is not None:
                break
            current = _attribute(_docx_property(ancestor, 'basedOn'), 'val')
        levels[identity] = None if invalid else (base_level if level is None else level)
    if len(defaults) > 1:
        flags.append('docx_heading_style_unresolved')
    default_level = levels[defaults[0]] if len(defaults) == 1 else (None if len(defaults) > 1 else base_level)
    return levels, default_level, flags


def _table_chunks(table, version_id, index, *, config=None, table_path=None):
    config = config or {}
    table_path = table_path or str(index)
    table_id = f'{source_prefix(version_id)}:table:{table_path}'
    rows, flags, nested = [], [], []
    active_merges, origins = {}, {}
    grid = _docx_property(table, 'tblGrid')
    grid_width = len(list(grid)) if grid is not None else 0
    header_rows = []
    for number, row in enumerate(_docx_table_nodes(table, 'tr'), 1):
        properties = _docx_property(row, 'trPr')
        before = _docx_grid_value(properties, 'gridBefore', 0)
        after = _docx_grid_value(properties, 'gridAfter', 0)
        marker = _docx_property(properties, 'tblHeader')
        declared_header = marker is not None and _attribute(marker, 'val', 'true') in {'true', '1', 'on'}
        if declared_header and len(header_rows) == number - 1:
            header_rows.append(number)
        elif declared_header:
            flags.append('docx_table_header_noncontiguous')
        column, cells, next_merges = before + 1, [], {}
        for ordinal, cell in enumerate(_docx_table_nodes(row, 'tc'), 1):
            properties = _docx_property(cell, 'tcPr')
            span = _docx_grid_value(properties, 'gridSpan', 1)
            merge = _docx_property(properties, 'vMerge')
            mode = _attribute(merge, 'val', 'continue') if merge is not None else ''
            paragraph_nodes = list(_docx_table_nodes(cell, 'p'))
            from .docx_math import paragraph_math
            parsed = [paragraph_math(paragraph, config.get('_docx_equations', {})) for paragraph in paragraph_nodes]
            paragraphs = [value[0] for value in parsed]
            formula_sources = []
            for cell_paragraph, (_, values, findings) in enumerate(parsed, 1):
                flags.extend(findings)
                formula_sources.extend({**value, 'table_path': table_path, 'row': number,
                    'cell': ordinal, 'cell_paragraph': cell_paragraph} for value in values)
            numbering_records, numbering_flags = _docx_numbering_records(paragraph_nodes, config)
            flags.extend(numbering_flags)
            text = '\n'.join(paragraphs)
            locator = {'section': f'table-{table_path}', 'table': index, 'table_path': table_path,
                       'row': number, 'cell': ordinal, 'column_start': column, 'column_end': column + span - 1}
            if formula_sources:
                locator['formula_sources'] = formula_sources
            entry = {'row': number, 'row_end': number, 'column_start': column, 'column_end': column + span - 1,
                     'grid_span': span, 'text': text, 'paragraphs': paragraphs, 'vertical_merge': mode,
                     'merge_origin': None, 'locator': locator}
            if numbering_records:
                entry['numbering_records'] = numbering_records
            key = (column, column + span - 1)
            if mode == 'restart':
                entry['merge_origin'] = {'row': number, 'column': column}
                next_merges[key] = entry
            elif mode == 'continue' and key in active_merges:
                origin = active_merges[key]
                origin['row_end'] = number
                entry['merge_origin'] = dict(origin['merge_origin'])
                next_merges[key] = origin
                if text.strip():
                    flags.append('docx_table_merge_content_conflict')
            elif mode:
                flags.append('docx_table_merge_invalid')
            horizontal = _docx_property(properties, 'hMerge')
            if horizontal is not None:
                entry['legacy_horizontal_merge'] = _attribute(horizontal, 'val', 'continue')
                flags.append('docx_table_legacy_merge_unresolved')
            if _docx_has_fields(cell):
                flags.append('docx_table_field_value_unverified')
            origins[(number, column)] = entry
            cells.append(entry)
            for child_index, child in enumerate(_docx_table_nodes(cell, 'tbl'), 1):
                nested.append((child, f'{table_path}/r{number}/c{ordinal}/t{child_index}'))
            column += span
        if not cells:
            raise ValueError('invalid_docx_package')
        grid_width = max(grid_width, column - 1 + after)
        rows.append({'number': number, 'cells': cells, 'grid_before': before, 'grid_after': after,
                     'text': ' | '.join(cell['text'] for cell in cells)})
        active_merges = next_merges
    headers = [row['text'] for row in rows if row['number'] in header_rows]
    header_cells = [cell for row in rows if row['number'] in header_rows for cell in row['cells']]
    maximum, overlap = config.get('chunk_size', 2000), config.get('chunk_overlap', 0)
    groups, group = [], []
    for row in rows:
        if text_size(row['text'], config) > maximum:
            flags.append('docx_table_row_exceeds_chunk_size')
        if group and text_size('\n'.join(item['text'] for item in [*group, row]), config) > maximum:
            groups.append(group)
            trailing = []
            for previous in reversed(group[1:]):
                candidate = '\n'.join(item['text'] for item in [previous, *trailing])
                if text_size(candidate, config) > overlap or text_size(candidate + '\n' + row['text'], config) > maximum:
                    break
                trailing.insert(0, previous)
            group = trailing
        group.append(row)
    if group:
        groups.append(group)
    chunks = []
    for group in groups:
        text = '\n'.join(row['text'] for row in group)
        if not any(cell['text'].strip() for row in group for cell in row['cells']):
            flags.append('docx_table_empty_rows')
            continue
        cells = [cell for row in group for cell in row['cells']]
        numbers = [row['number'] for row in group]
        merge_origins = {(cell['merge_origin']['row'], cell['merge_origin']['column'])
                         for cell in cells if cell['merge_origin'] and cell['merge_origin']['row'] not in numbers}
        merge_cells = [origins[key] for key in sorted(merge_origins)]
        sources = {(cell['row'], cell['column_start']): cell['locator'] for cell in cells + header_cells + merge_cells}
        locator = {'section': f'table-{table_path}', 'table': index, 'table_path': table_path,
                   'table_id': table_id, 'row_start': min(numbers), 'row_end': max(numbers)}
        formula_sources = [value for cell in cells for value in cell['locator'].get('formula_sources', [])]
        if formula_sources:
            locator['formula_sources'] = formula_sources
        table_data = {'table_id': table_id, 'kind': 'docx_rows', 'grid_width': grid_width,
                      'row_numbers': numbers, 'rows': [[cell['text'] for cell in row['cells']] for row in group],
                      'cells': cells, 'row_grid': [{'row': row['number'], 'before': row['grid_before'],
                                                 'after': row['grid_after']} for row in group],
                      'headers': headers, 'header_rows': header_rows, 'header_cells': header_cells,
                      'header_status': 'declared' if header_rows else 'unconfirmed', 'merge_origins': merge_cells}
        chunks.append(make_source_chunk(f'{source_prefix(version_id)}:t{table_path}:rows{min(numbers)}-{max(numbers)}',
            version_id, text, locator, content_kind='table_row_group', source_spans=tuple(sources.values()),
            table_data=table_data, context_header='\n'.join(headers), table_id=table_id))
    for child, child_path in nested:
        child_chunks, child_flags = _table_chunks(child, version_id, index, config=config, table_path=child_path)
        chunks.extend(child_chunks)
        flags.extend(child_flags)
    return chunks, flags


def _docx_note_chunks(archive, body, version_id, config):
    references = {}
    active_comments = set()
    paragraph_index = 0
    table_index = 0
    for child in _docx_table_nodes(body, ('p', 'tbl')):
        kind = _local_name(child.tag)
        if kind == 'p':
            paragraph_index += 1
            paragraphs = [(child, {'paragraph': paragraph_index})]
        elif kind == 'tbl':
            table_index += 1
            paragraphs = [(paragraph, {'table': table_index, 'table_paragraph': index})
                          for index, paragraph in enumerate(
                              (node for node in child.iter() if _local_name(node.tag) == 'p'), 1)]
        else:
            continue
        for paragraph, locator in paragraphs:
            targets = {('comment', note_id) for note_id in active_comments}
            for node in paragraph.iter():
                tag = _local_name(node.tag)
                note_id = _attribute(node, 'id')
                if tag in {'footnoteReference', 'endnoteReference', 'commentReference'}:
                    targets.add((tag.removesuffix('Reference'), note_id))
                elif tag == 'commentRangeStart':
                    active_comments.add(note_id)
                    targets.add(('comment', note_id))
                elif tag == 'commentRangeEnd':
                    targets.add(('comment', note_id))
                    active_comments.discard(note_id)
            for target in sorted(targets):
                references.setdefault(target, []).append(dict(locator))
    chunks = []
    flags = []
    found = set()
    for kind, part in (('comment', 'word/comments.xml'), ('footnote', 'word/footnotes.xml'),
                       ('endnote', 'word/endnotes.xml')):
        if part not in archive.namelist():
            continue
        flags.append('comments_present' if kind == 'comment' else 'notes_present')
        value = archive.read(part)
        reject_unsafe_xml(value)
        root = ET.fromstring(value)
        for note in root:
            if _local_name(note.tag) != kind:
                continue
            if kind != 'comment' and _attribute(note, 'type', 'normal') != 'normal':
                continue
            note_id = _attribute(note, 'id')
            if not re.fullmatch(r'-?\d{1,10}', note_id) or (kind, note_id) in found:
                raise ValueError('invalid_docx_package')
            found.add((kind, note_id))
            anchors = references.get((kind, note_id), [])
            if not anchors:
                flags.append('note_unanchored')
            if any(_local_name(node.tag) in {'ins', 'del'} for node in note.iter()):
                flags.append('tracked_revisions')
            if _docx_has_fields(note):
                flags.append('docx_field_value_unverified')
            text = '\n\n'.join(_docx_cell_text(node).strip() for node in note.iter()
                               if _local_name(node.tag) == 'p')
            if not text.strip():
                flags.append('note_empty')
                continue
            locator = {'section': f'{kind}-{note_id}', 'note_kind': kind, 'note_id': note_id,
                       'source_part': part, 'body_references': anchors}
            numbering_records, numbering_flags = _docx_numbering_records(
                (node for node in note.iter() if _local_name(node.tag) == 'p'), config)
            flags.extend(numbering_flags)
            if numbering_records:
                locator['numbering_records'] = numbering_records
            chunks.extend(replace(chunk, content_kind=kind) if chunk.content_kind != 'parent' else chunk for chunk in _chunk_text(
                version_id, text, locator, f'{kind}:{note_id}',
                max_chars=config.get('chunk_size', 2000), overlap=config.get('chunk_overlap', 0),
                tokenizer=config.get('_tokenizer'), parent_size=config.get('parent_chunk_size')))
    if references.keys() - found:
        flags.append('note_reference_missing')
    return chunks, flags


def _parse_docx(path, version_id, *, config=None):
    config = config or {}
    flags = []
    chunks = []
    with zipfile.ZipFile(path) as archive:
        archive_budget = enforce_archive_budget(archive)
        names = set(archive.namelist())
        if 'word/document.xml' not in names:
            raise ValueError('invalid_docx_package')
        flags.extend(office_risk_flags(archive, 'word'))
        document_xml = archive.read('word/document.xml')
        reject_unsafe_xml(document_xml)
        root = ET.fromstring(document_xml)
        from .docx_math import equation_index
        equations = equation_index(archive, root)
        body = next((node for node in root.iter()
                     if _local_name(node.tag) == 'body'), root)
        paragraph_index = 0
        table_index = 0
        heading_levels, default_level, style_flags = _docx_heading_styles(archive)
        flags.extend(style_flags)
        numbering_bundle = read_numbering(archive)
        config = {**config, '_docx_numbering': numbering_bundle,
                  '_docx_equations': equations, '_docx_formula_flags': flags}
        headings = []
        if any(_local_name(node.tag) in {'ins', 'del'} for node in body.iter()):
            flags.append('tracked_revisions')
        if _docx_has_fields(body):
            flags.append('docx_field_value_unverified')
        for child in _docx_table_nodes(body, ('p', 'tbl')):
            kind = _local_name(child.tag)
            if kind == 'p':
                paragraph_index += 1
                if any(_local_name(node.tag) in {'ins', 'del'}
                       for node in child.iter()):
                    flags.append('tracked_revisions')
                properties = _docx_property(child, 'pPr')
                try:
                    level = _docx_outline_level(properties)
                except ValueError:
                    level = 9
                    headings.clear()
                    flags.append('docx_outline_invalid')
                style_id = _attribute(_docx_property(properties, 'pStyle'), 'val')
                if level is None:
                    level = heading_levels.get(style_id, default_level)
                if level is None:
                    headings.clear()
                    level = 9
                text = _docx_cell_text(child).strip()
                numbering = paragraph_numbering(child, numbering_bundle)
                if numbering is not None and numbering['status'] != 'disabled':
                    flags.append('docx_numbering_unverified' if numbering['status'] == 'definition_unverified' else 'docx_numbering_unresolved')
                if level < 9 and text:
                    while headings and headings[-1]['level'] >= level:
                        headings.pop()
                    headings.append({'level': level, 'text': text,
                        'locator': {'section': style_id or f'paragraph-{paragraph_index}',
                                    'paragraph': paragraph_index, 'outline_level': level}})
                for chunk in _paragraph_chunk(child, version_id, paragraph_index, config=config):
                    locator = {**chunk.locator, **({'outline_level': level} if level < 9 else {})}
                    if numbering is not None:
                        locator['numbering'] = numbering
                    spans = [dict(locator), *[dict(heading['locator']) for heading in headings
                                             if heading['locator']['paragraph'] != paragraph_index]]
                    if numbering is not None and numbering['source_sha256'] is not None and numbering['status'] != 'disabled':
                        spans.append({'source_part': numbering['source_part'], 'num_id': numbering['num_id'], 'level': numbering['level']})
                    chunks.append(replace(chunk, locator=locator, source_spans=spans,
                        section_path=tuple(heading['text'] for heading in headings),
                        context_header='\n'.join(heading['text'] for heading in headings)))
            elif kind == 'tbl':
                table_index += 1
                if any(_local_name(node.tag) in {'ins', 'del'}
                       for node in child.iter()):
                    flags.append('tracked_revisions')
                table_chunks, table_flags = _table_chunks(child, version_id, table_index, config=config)
                chunks.extend(replace(chunk, section_path=tuple(heading['text'] for heading in headings),
                    context_header='\n'.join([*[heading['text'] for heading in headings],
                                             *([chunk.context_header] if chunk.context_header else [])]),
                    source_spans=tuple([*[dict(heading['locator']) for heading in headings], *chunk.source_spans]))
                    for chunk in table_chunks)
                flags.extend(table_flags)
        for prefix, marker in (('header', 'word/header'), ('footer', 'word/footer')):
            for name in sorted(item for item in names
                               if item.startswith(marker) and item.endswith('.xml')):
                header_xml = archive.read(name)
                reject_unsafe_xml(header_xml)
                header_root = ET.fromstring(header_xml)
                if _docx_has_fields(header_root):
                    flags.append('docx_field_value_unverified')
                text = '\n'.join(_docx_cell_text(node).strip() for node in header_root.iter()
                                 if _local_name(node.tag) == 'p')
                if text.strip():
                    numbering_records, numbering_flags = _docx_numbering_records(
                        (node for node in header_root.iter() if _local_name(node.tag) == 'p'), config)
                    flags.extend(numbering_flags)
                    chunks.extend(_chunk_text(
                        version_id, text, {'section': prefix, prefix: name,
                            **({'numbering_records': numbering_records} if numbering_records else {})}, prefix + ':' + name,
                        max_chars=config.get('chunk_size', 2000),
                        overlap=config.get('chunk_overlap', 0), tokenizer=config.get('_tokenizer'),
                        parent_size=config.get('parent_chunk_size')))
        note_chunks, note_flags = _docx_note_chunks(archive, body, version_id, config)
        chunks.extend(note_chunks)
        flags.extend(note_flags)
    if not chunks:
        flags.append('empty_content')
    flags.extend(text_risk_flags(chunks))
    # Keep the measured preflight budget in the quality flags record without
    # treating a normal package as a security approval.
    if archive_budget.get('expanded_bytes', 0) < 0:  # pragma: no cover - invariant
        flags.append('archive_budget_invalid')
    return chunks, sorted(set(flags))


def _excel_column_number(value):
    result = 0
    for char in value or '':
        if not ('A' <= char <= 'Z'):
            break
        result = result * 26 + ord(char) - ord('A') + 1
    return result


def _cell_in_range(address, cell_range):
    try:
        start, end = cell_range.split(':', 1)
        start_match = re.fullmatch(r'([A-Z]+)([0-9]+)', start.upper())
        end_match = re.fullmatch(r'([A-Z]+)([0-9]+)', end.upper())
        current_match = re.fullmatch(r'([A-Z]+)([0-9]+)', address.upper())
        if not start_match or not end_match or not current_match:
            return False
        return (_excel_column_number(start_match.group(1))
                <= _excel_column_number(current_match.group(1))
                <= _excel_column_number(end_match.group(1))
                and int(start_match.group(2)) <= int(current_match.group(2))
                <= int(end_match.group(2)))
    except (TypeError, ValueError):
        return False


def _safe_zip_target(target):
    return package_target(target)


def _shared_strings(archive):
    if 'xl/sharedStrings.xml' not in archive.namelist():
        return []
    value = archive.read('xl/sharedStrings.xml')
    reject_unsafe_xml(value)
    root = ET.fromstring(value)
    return [string_value(item) for item in root if _local_name(item.tag) == 'si']


def _xlsx_row_groups(chunks, config):
    row_map = {}
    flags = []
    seen = set()
    for chunk in chunks:
        match = re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})', chunk.locator['cell'])
        if not match or _excel_column_number(match.group(1)) > 16384 or int(match.group(2)) > 1048576:
            raise ValueError('invalid_xlsx_package')
        key = (chunk.locator['sheet'], chunk.table_id, int(match.group(2)))
        coordinate = (chunk.locator['sheet'], chunk.locator['cell'])
        if coordinate in seen:
            raise ValueError('invalid_xlsx_package')
        seen.add(coordinate)
        row_map.setdefault(key, {'key': key, 'cells': []})['cells'].append(chunk)
    sequences = {key[:2]: index for index, key in enumerate(row_map)}
    rows = sorted(row_map.values(), key=lambda row: (sequences[row['key'][:2]], row['key'][2]))
    maximum = config.get('chunk_size', 2000)
    overlap = config.get('chunk_overlap', 0)
    groups = []
    group = []
    for row in rows:
        row['cells'].sort(key=lambda cell: cell_coordinate(cell.locator['cell'])[0])
        row['text'] = ' | '.join(cell.text for cell in row['cells'])
        row['isolated'] = any(cell.table_data.get('merged_range') or cell.table_data.get('row_hidden')
                              or cell.table_data.get('column_hidden') for cell in row['cells'])
        if text_size(row['text'], config) > maximum:
            flags.append('xlsx_row_exceeds_chunk_size')
        same_sequence = bool(group and group[-1]['key'][:2] == row['key'][:2]
                             and group[-1]['key'][2] + 1 == row['key'][2]
                             and group[-1]['cells'][0].table_data.get('header_status') == row['cells'][0].table_data.get('header_status'))
        if group and (not same_sequence or row['isolated'] or group[-1]['isolated']
                      or text_size('\n'.join(item['text'] for item in [*group, row]), config) > maximum):
            groups.append(group)
            trailing = []
            if same_sequence and not row['isolated'] and not group[-1]['isolated']:
                # Whole rows only; never repeat an entire preceding group.
                for previous in reversed(group[1:]):
                    candidate = '\n'.join(item['text'] for item in [previous, *trailing])
                    if text_size(candidate, config) > overlap or text_size(candidate + '\n' + row['text'], config) > maximum:
                        break
                    trailing.insert(0, previous)
            group = trailing
        group.append(row)
    if group:
        groups.append(group)
    result = []
    for group in groups:
        cells = [cell for row in group for cell in row['cells']]
        first = cells[0]
        source = first.source if type(first) is IntakeFragment else first.version_id
        prefix = source_prefix(source)
        numbers = [row['key'][2] for row in group]
        columns = [re.match(r'[A-Z]+', cell.locator['cell']).group() for cell in cells]
        low = min(columns, key=_excel_column_number)
        high = max(columns, key=_excel_column_number)
        locator = (dict(first.locator) if len(cells) == 1 else {
            'sheet': first.locator['sheet'], 'cell': f'{low}{min(numbers)}:{high}{max(numbers)}'})
        locator.update(row_start=min(numbers), row_end=max(numbers))
        structure = {key: first.table_data[key] for key in ('table_definition', 'headers', 'header_cells',
            'header_cell_refs', 'column_header_refs', 'header_status') if key in first.table_data}
        table_data = {**(first.table_data if len(cells) == 1 else {}), **structure,
            'kind': 'xlsx_rows', 'sheet': first.locator['sheet'], 'row_numbers': numbers,
            'rows': [[cell.text for cell in row['cells']] for row in group],
            'row_cell_refs': [[cell.locator['cell'] for cell in row['cells']] for row in group],
            'cells': [dict(cell.table_data) for cell in cells], 'header_status': structure.get('header_status', 'unconfirmed')}
        # Shared table context is attached once to a row group, not duplicated
        # into every cell's raw value/format record.
        table_data['cells'] = [{key: value for key, value in cell.table_data.items() if key not in structure} for cell in cells]
        header_cells = structure.get('header_cells', [])
        header_context = [' | '.join(values) for values in structure.get('headers', [])]
        format_context = [f'{cell.locator["cell"]}：原始值；格式ID {cell.table_data["number_format"]["num_fmt_id"]}，显示未换算'
                          for cell in cells if cell.table_data.get('number_format', {}).get('status') in {'unverified', 'unresolved'}]
        if len(format_context) > 32:
            format_context = ['数值为原始值，单元格显示格式未换算。']
        result.append(make_source_chunk(
            first.chunk_id if len(cells) == 1 else f'{first.table_id or prefix + ":sheet:" + first.locator["sheet"]}:rows{min(numbers)}-{max(numbers)}',
            source, '\n'.join(row['text'] for row in group), locator,
            content_kind='table', source_spans=tuple(dict(cell.locator) for cell in cells) + tuple(
                {'sheet': cell['sheet'], 'cell': cell['cell'], **({'merged_range': cell['merged_range']} if cell.get('merged_range') else {})}
                for cell in header_cells), table_data=table_data,
            context_header='\n'.join([*header_context, *format_context]),
            table_id=first.table_id or f'{prefix}:sheet:{first.locator["sheet"]}'))
    return result, flags


def _parse_xlsx(path, version_id, *, config=None):
    flags = []
    chunks = []
    with zipfile.ZipFile(path) as archive:
        archive_budget = enforce_archive_budget(archive)
        names = set(archive.namelist())
        if 'xl/workbook.xml' not in names:
            raise ValueError('invalid_xlsx_package')
        flags.extend(office_risk_flags(archive, 'xl'))
        shared = _shared_strings(archive)
        styles = load_cell_styles(archive)
        workbook_xml = archive.read('xl/workbook.xml')
        reject_unsafe_xml(workbook_xml)
        workbook = ET.fromstring(workbook_xml)
        workbook_properties = next((node for node in workbook if _local_name(node.tag) == 'workbookPr'), None)
        date_flag = _attribute(workbook_properties, 'date1904', '0')
        if date_flag not in {'0', '1', 'true', 'false'}:
            raise ValueError('invalid_xlsx_package')
        date_system = '1904' if date_flag in {'1', 'true'} else '1900'
        relationships = {}
        table_identities = set()
        table_parts = set()
        rel_name = 'xl/_rels/workbook.xml.rels'
        if rel_name in names:
            try:
                relationships = load_relationships(archive, rel_name)
            except (ValueError, ET.ParseError):
                # A malformed relationship part cannot be trusted to resolve
                # worksheet targets.  Keep the package isolated and route it
                # to review instead of failing after partially reading sheets.
                flags.append('xml_external_entity')
        for sheet in (node for node in workbook.iter()
                      if _local_name(node.tag) == 'sheet'):
            sheet_name = _attribute(sheet, 'name', 'sheet')
            if _attribute(sheet, 'state', 'visible') != 'visible':
                flags.append('hidden_content')
            rel_id = _attribute(sheet, 'id')
            relationship = relationships.get(rel_id, {})
            target = _safe_zip_target(relationship.get('Target')) if relationship.get('TargetMode', 'Internal') == 'Internal' else ''
            if not target or target not in names:
                flags.append('missing_sheet_target')
                continue
            sheet_xml = archive.read(target)
            reject_unsafe_xml(sheet_xml)
            root = ET.fromstring(sheet_xml)
            tables = load_sheet_tables(archive, target, root)
            for table in tables:
                if table['id'] in table_identities or table['source_part'] in table_parts:
                    raise ValueError('invalid_xlsx_package')
                table_identities.add(table['id'])
                table_parts.add(table['source_part'])
            sheet_chunks = []
            merged_ranges = [_attribute(node, 'ref') for node in root.iter()
                             if _local_name(node.tag) == 'mergeCell'
                             and _attribute(node, 'ref')]
            for merged_range in merged_ranges:
                cell_range(merged_range)
            hidden_columns = []
            column_styles = []
            for col in (node for node in root.iter()
                        if _local_name(node.tag) == 'col'):
                if _attribute(col, 'style', None) is not None:
                    low, high = int(_attribute(col, 'min')), int(_attribute(col, 'max'))
                    if not 1 <= low <= high <= 16384:
                        raise ValueError('invalid_xlsx_package')
                    column_styles.append({'min': low, 'max': high, **dict(col.attrib)})
                if _attribute(col, 'hidden', '0') in {'1', 'true'}:
                    try:
                        hidden_columns.append((int(_attribute(col, 'min', '1')),
                                               int(_attribute(col, 'max', '1'))))
                    except ValueError:
                        pass
                    flags.append('hidden_content')
            conditional_formats = []
            for conditional in root.findall('./{*}conditionalFormatting'):
                ranges = _attribute(conditional, 'sqref').split()
                if not ranges:
                    raise ValueError('invalid_xlsx_package')
                conditional_formats.append({'sqref': _attribute(conditional, 'sqref'),
                    'bounds': [cell_range(reference) for reference in ranges],
                    'rules': [{'attributes': dict(rule.attrib), 'formulas': [node.text or '' for node in rule.findall('./{*}formula')]}
                              for rule in conditional.findall('./{*}cfRule')]})
            for row in (node for node in root.iter()
                        if _local_name(node.tag) == 'row'):
                row_hidden = _attribute(row, 'hidden', '0') in {'1', 'true'}
                if row_hidden:
                    flags.append('hidden_content')
                for cell in (node for node in row
                             if _local_name(node.tag) == 'c'):
                    address = _attribute(cell, 'r')
                    cell_type = _attribute(cell, 't')
                    formula = next((child for child in cell
                                    if _local_name(child.tag) == 'f'), None)
                    value_node = next((child for child in cell
                                       if _local_name(child.tag) == 'v'), None)
                    inline = next((child for child in cell if _local_name(child.tag) == 'is'), None)
                    raw_value = _xml_text(value_node) if value_node is not None else ''
                    if cell_type == 's':
                        try:
                            if not re.fullmatch(r'[0-9]+', raw_value):
                                raise ValueError('invalid_shared_string')
                            text = shared[int(raw_value)]
                        except (ValueError, IndexError):
                            text = ''
                            flags.append('shared_string_missing')
                    elif cell_type == 'b':
                        text = 'TRUE' if raw_value == '1' else 'FALSE'
                        if raw_value not in {'0', '1'}:
                            flags.append('xlsx_boolean_value_invalid')
                    elif cell_type == 'inlineStr':
                        text = string_value(inline)
                    else:
                        text = string_value(inline) if inline is not None else raw_value
                    number_format = cell_number_format(_attribute(cell, 's', None), styles)
                    column_number, row_number = cell_coordinate(address)
                    row_style = {key: value for key, value in row.attrib.items() if key in {'s', 'customFormat'}}
                    applied_columns = [column for column in column_styles if int(column['min']) <= column_number <= int(column['max'])]
                    applied_conditions = [conditional for conditional in conditional_formats if any(
                        left <= column_number <= right and top <= row_number <= bottom
                        for left, top, right, bottom in conditional['bounds'])]
                    if row_style.get('s') is not None or applied_columns or applied_conditions:
                        if number_format['status'] == 'general':
                            number_format['status'] = 'unverified'
                        flags.append('xlsx_format_inheritance_unverified')
                    if number_format['status'] == 'unresolved':
                        flags.append('xlsx_style_unresolved')
                    elif cell_type not in {'s', 'inlineStr', 'str', 'b', 'e'} and number_format['status'] != 'general':
                        flags.append('xlsx_number_format_unverified')
                    cell_data = {
                        'sheet': sheet_name, 'cell': address,
                        'data_type': cell_type or 'n', 'value': text,
                        'raw_value': raw_value,
                        'number_format': number_format, 'date_system': date_system,
                        'row_style': row_style, 'column_styles': applied_columns,
                        'conditional_formats': applied_conditions,
                        'formula': _xml_text(formula) if formula is not None else None,
                        'formula_attributes': dict(formula.attrib) if formula is not None else {},
                        'cached_value': raw_value if formula is not None and value_node is not None else None,
                        'value_status': ('missing_cache' if not raw_value else 'unverified_cache')
                                        if formula is not None else 'literal',
                        'sheet_hidden': _attribute(sheet, 'state', 'visible') != 'visible',
                        'row_hidden': row_hidden,
                    }
                    if formula is not None:
                        formula_text = _xml_text(formula)
                        if value_node is None or not raw_value:
                            flags.append('formula_value_missing')
                        else:
                            flags.append('formula_value_unverified')
                        text = f'formula={formula_text} value={text}'
                    match = re.match(r'([A-Z]+)', address or '')
                    column_number = _excel_column_number(match.group(1)) if match else 0
                    cell_data['column_hidden'] = any(low <= column_number <= high
                                                     for low, high in hidden_columns)
                    if row_hidden or any(low <= column_number <= high
                                         for low, high in hidden_columns):
                        flags.append('hidden_content')
                    if not text:
                        continue
                    locator = {'sheet': sheet_name, 'cell': address}
                    merged = next((item for item in merged_ranges
                                   if _cell_in_range(address, item)), None)
                    if merged:
                        locator['merged_range'] = merged
                    cell_data['merged_range'] = merged
                    sheet_chunks.append(make_source_chunk(
                        f'{source_prefix(version_id)}:{sheet_name}:{address}', version_id,
                        text, locator, table_data=cell_data))
            for table in tables:
                left, top, right, bottom = table['bounds']
                members = [cell for cell in sheet_chunks if left <= cell_coordinate(cell.locator['cell'])[0] <= right
                           and top <= cell_coordinate(cell.locator['cell'])[1] <= bottom]
                headers = [cell for cell in members if cell_coordinate(cell.locator['cell'])[1] < top + table['header_row_count']]
                header_rows = sorted({cell_coordinate(cell.locator['cell'])[1] for cell in headers})
                header_groups = [[cell for cell in headers if cell_coordinate(cell.locator['cell'])[1] == number]
                                 for number in header_rows]
                for header_group in header_groups:
                    header_group.sort(key=lambda cell: cell_coordinate(cell.locator['cell'])[0])
                header_status = 'declared' if table['header_row_count'] else 'declared_no_header'
                if table['header_row_count'] > 1:
                    flags.append('xlsx_multiple_header_rows_unverified')
                    header_status = 'declared_multiple_unverified'
                elif table['header_row_count'] == 1 and (
                        len(headers) != len(table['columns']) or any(
                            cell.text != column['name'] for cell, column in zip(
                                sorted(headers, key=lambda cell: cell_coordinate(cell.locator['cell'])[0]), table['columns']))):
                    flags.append('xlsx_header_definition_mismatch')
                    header_status = 'declared_mismatch'
                structure = {'table_definition': table, 'headers': [[cell.text for cell in group] for group in header_groups],
                    'header_cells': [dict(cell.table_data) for group in header_groups for cell in group],
                    'header_cell_refs': [[cell.locator['cell'] for cell in group] for group in header_groups],
                    'header_status': header_status}
                for cell in members:
                    column = table['columns'][cell_coordinate(cell.locator['cell'])[0] - left]
                    if table['format_declarations'] or any(key.endswith('DxfId') or key.endswith('CellStyle') for key in column):
                        if cell.table_data['number_format']['status'] == 'general':
                            cell.table_data['number_format']['status'] = 'unverified'
                        flags.append('xlsx_format_inheritance_unverified')
                    cell.table_data.update(structure)
                member_ids = {cell.chunk_id for cell in members}
                sheet_chunks = [replace(cell, table_id=f'{source_prefix(version_id)}:xlsx:table:{table["id"]}')
                                if cell.chunk_id in member_ids else cell for cell in sheet_chunks]
            if not tables:
                attach_headers(sheet_chunks, [cell_range(ref) for ref in merged_ranges])
            chunks.extend(sheet_chunks)
    chunks, row_flags = _xlsx_row_groups(chunks, config or {})
    flags.extend(row_flags)
    if not chunks:
        flags.append('empty_content')
    flags.extend(text_risk_flags(chunks))
    if archive_budget.get('expanded_bytes', 0) < 0:  # pragma: no cover - invariant
        flags.append('archive_budget_invalid')
    return chunks, sorted(set(flags))


def _table_parent_rows(chunk):
    rows = (chunk.table_data or {}).get('rows')
    if not chunk.table_id or chunk.parent_id or not isinstance(rows, list) or not rows or not all(isinstance(row, list) for row in rows):
        return None
    numbers = chunk.table_data.get('row_numbers')
    if numbers is None:
        start, end = chunk.locator.get('row_start', 1), chunk.locator.get('row_end', len(rows))
        numbers, rows = list(range(start, end + 1)), rows[start - 1:end]
    if len(numbers) != len(rows) or any(type(number) is not int or number < 1 for number in numbers):
        raise ValueError('parser_product_invalid')
    return dict(zip(numbers, rows))


def _attach_table_parents(chunks, config):
    groups, group, rows = [], [], {}
    maximum = config['parent_chunk_size']
    for chunk in chunks:
        current = _table_parent_rows(chunk)
        candidate = {**rows, **(current or {})}
        candidate_text = '\n'.join(' | '.join(cell if isinstance(cell, str) else '' for cell in row)
                                   for _, row in sorted(candidate.items()))
        if group and (not current or chunk.table_id != group[-1].table_id
                      or min(current) > max(rows) + 1 or text_size(candidate_text, config) > maximum):
            groups.append((group, rows))
            group, rows = [], {}
        if not current:
            continue
        group.append(chunk)
        rows.update(current)
    if group:
        groups.append((group, rows))
    parents, links = [], {}
    for number, (group, rows) in enumerate(groups, 1):
        first = group[0]
        text = '\n'.join(' | '.join(cell if isinstance(cell, str) else '' for cell in row)
                         for _, row in sorted(rows.items()))
        if (len(group) < 2 and text_size(text, config) <= config['chunk_size']) or text_size(text, config) > maximum:
            continue
        locator = {**first.locator, 'row_start': min(rows), 'row_end': max(rows)}
        spans = [dict(span) for child in group for span in child.source_spans]
        if 'cell' in locator:
            columns = [re.match(r'[A-Z]+', span['cell']).group() for span in spans if re.fullmatch(r'[A-Z]+[0-9]+', span.get('cell', ''))]
            if columns:
                low, high = min(columns, key=_excel_column_number), max(columns, key=_excel_column_number)
                locator['cell'] = f'{low}{min(rows)}:{high}{max(rows)}'
        if 'source_spans' in locator:
            locator['source_spans'] = spans
        parent = replace(first, chunk_id=f'{first.table_id}:parent:{number}', text=text, locator=locator,
            parent_id=None, content_kind='parent', source_spans=spans,
            table_data={'kind': 'table_parent', 'table_id': first.table_id, 'row_numbers': sorted(rows),
                        'rows': [row for _, row in sorted(rows.items())],
                        'child_chunk_ids': [child.chunk_id for child in group],
                        'headers': first.table_data.get('headers', []),
                        'header_status': first.table_data.get('header_status', 'unconfirmed')})
        if any(child.text not in parent.text for child in group):
            raise ValueError('parser_product_invalid')
        parents.append(parent)
        links.update({child.chunk_id: parent.chunk_id for child in group})
    return parents + [replace(chunk, parent_id=links[chunk.chunk_id]) if chunk.chunk_id in links else chunk for chunk in chunks]


def parse_intake_input(path, source, parser):
    """Reuse the native adapters without tokenizers, parents or formal versions."""
    if type(source) is not IntakeSource:
        raise ValueError('Invalid intake source')
    config = {'chunk_size': 2000, 'chunk_overlap': 0}
    if parser == 'text':
        return _parse_text(path, source, config=config)
    if parser == 'docx':
        return _parse_docx(path, source, config=config)
    if parser == 'xlsx':
        return _parse_xlsx(path, source, config=config)
    if parser == 'xls':
        from .excel_biff import parse_biff8
        return parse_biff8(path, source, config=config)
    if parser in {'pdf', 'pdfplumber'}:
        raise ValueError('pdf_backend_unavailable')
    raise ValueError('unsupported_parser')


def parse_input(path, version_id, parser, *, config=None, docx_source_sha256=None, txt_batch=False):
    from .process_config import resolve_process_config
    config = resolve_process_config(config)
    batch_text = (txt_batch is True and parser == 'text' and config.get('parent_chunk_size') is None
                  and config.get('tokenizer_snapshot') is not None)
    if config.get('tokenizer_snapshot') is not None:
        if parser not in {'text', 'docx', 'xlsx', 'xls', 'pdf', 'pdfplumber', 'mineru'}:
            raise ValueError('tokenizer_parser_unsupported')
        factory = PinnedTokenizer
        if batch_text:
            from .txt_batch import TextTokenizer
            factory = TextTokenizer
        config['_tokenizer'] = factory(Path(path).parent / 'tokenizer.json', config['tokenizer_snapshot'])
    unit = 'token' if config.get('_tokenizer') is not None else 'character'
    if parser == 'text':
        chunks, flags = _parse_text(path, version_id, config=config)
        record = unicode_record(chunks)
    elif parser == 'docx':
        chunks, flags = _parse_docx(path, version_id, config=config)
        record = {**unicode_record(chunks), 'parser_version': 'docx-native-tables-v4-source-formula-image-v1',
            'row_chunking': {'unit': unit, 'chunk_size': config['chunk_size'],
                             'chunk_overlap': config['chunk_overlap'], 'overlap_boundary': 'whole_rows'}}
    elif parser == 'mineru':
        from .mineru_result import parse_mineru_result
        chunks, flags, record = parse_mineru_result(path, version_id, config=config,
                                                    docx_source_sha256=docx_source_sha256)
    elif parser == 'pdf_metadata':
        from .mineru_result import inspect_pdf_source
        chunks, flags, record = inspect_pdf_source(path, docx_source_sha256=docx_source_sha256)
    elif parser in {'xlsx', 'xls'}:
        if parser == 'xls':
            from .excel_biff import parse_biff8
            chunks, flags = parse_biff8(path, version_id, config=config)
        else:
            chunks, flags = _parse_xlsx(path, version_id, config=config)
        record = {**unicode_record(chunks), 'parser_version': f'{parser}-native-rows-v4-ledger-headers',
            'row_chunking': {'unit': unit, 'chunk_size': config['chunk_size'],
                             'chunk_overlap': config['chunk_overlap'], 'overlap_boundary': 'whole_rows'}}
    else:
        raise ValueError('unsupported_parser')
    if config.get('parent_chunk_size') is not None and parser != 'mineru':
        chunks = _attach_table_parents(chunks, config)
    if unit == 'token':
        record['token_chunking'] = (config['_tokenizer'].counts(chunks, config) if batch_text else
                                    token_chunking_record(chunks, config, config['_tokenizer']))
        if any(entry['tokens'] > entry['budget'] for entry in record['token_chunking']['counts']):
            flags = sorted(set(flags) | {'chunk_exceeds_token_budget'})
    if config.get('parent_chunk_size') is not None:
        record['parent_chunking'] = {'unit': unit, 'parent_size': config['parent_chunk_size'],
            'child_size': config['chunk_size'], 'child_overlap': config['chunk_overlap'],
            'parent_count': sum(chunk.content_kind == 'parent' for chunk in chunks),
            'linked_children': sum(chunk.parent_id is not None for chunk in chunks)}
    return chunks, flags, record
