"""Adapt MinerU 4.3 Tasks MiddleJson to the existing page-bound evidence input."""

import math


LOCAL_RESULT_MEMBER = 'middle_json.json'
LOCAL_EXTRACTION = 'mineru_docvortex_middle_v2'
LOCAL_PARSER_VERSION = 'mineru-local-4.3.0-docvortex2-pai-chunks-v1'

_TEXT_BLOCKS = frozenset({'text', 'header', 'footer', 'page_number', 'aside_text',
                          'page_footnote', 'ref_text', 'equation'})
_HEADINGS = frozenset({'doc_title', 'paragraph_title'})


def _mapping(value):
    if not isinstance(value, dict):
        raise ValueError('mineru_result_invalid')
    return value


def _sequence(value):
    if not isinstance(value, list):
        raise ValueError('mineru_result_invalid')
    return value


def local_document_pages(document, page_count):
    """Require all pages of the submitted PDF, including explicit empty pages."""
    document = _mapping(document)
    metadata = _mapping(document.get('metadata'))
    producer = _mapping(metadata.get('producer'))
    source = _mapping(metadata.get('document'))
    extensions = _mapping(document.get('extensions'))
    parser = _mapping(extensions.get('mineru'))
    layout = _mapping(extensions.get('docvortex_layout'))
    if (document.get('schema') != 'docvortex.middle' or document.get('schema_version') != '2.0'
            or document.get('is_full_document') is not True or metadata.get('file_suffix') != 'pdf'
            or producer.get('name') != 'mineru' or producer.get('version') != '4.3.0'
            or source.get('page_count_kind') != 'physical' or type(source.get('page_count')) is not int
            or source['page_count'] != page_count or parser.get('tier') != 'standard'
            or parser.get('parse_mode') != 'ocr' or type(layout.get('version')) is not int
            or layout['version'] != 1):
        raise ValueError('mineru_content_schema_unsupported')
    pages = _sequence(document.get('pages'))
    frames = _sequence(layout.get('pages'))
    for entries in (pages, frames):
        if len(entries) != page_count or any(type(_mapping(entry).get('page_idx')) is not int
                or entry['page_idx'] != index for index, entry in enumerate(entries)):
            raise ValueError('mineru_source_location_invalid')
    return pages, frames


def _inline(content):
    if isinstance(content, str):
        return content
    parts = []
    for span in _sequence(content):
        span = _mapping(span)
        value = _inline(span.get('content'))
        if span.get('type') == 'equation_inline' and value:
            value = f'${value}$'
        styles = _sequence(span.get('styles', []))
        if 'superscript' in styles:
            value = f'<sup>{value}</sup>'
        elif 'subscript' in styles:
            value = f'<sub>{value}</sub>'
        parts.append(value)
    return ''.join(parts)


def _list_items(content, *, indexed, depth=0):
    for row in _sequence(content):
        row = _mapping(row)
        if row.get('type') in {'list', 'index'}:
            yield from _list_items(row.get('content'), indexed=indexed, depth=depth + 1)
        else:
            text = _inline(row.get('content')).strip()
            if text:
                yield f'{"    " * depth}- {text}' if indexed else text


def _visual_content(kind, content, box):
    captions, footnotes, body = [], [], []
    for child in _sequence(content):
        child = _mapping(child)
        child_type = child.get('type')
        if child_type == f'{kind}_caption':
            captions.append(_inline(child.get('content')))
        elif child_type == f'{kind}_footnote':
            footnotes.append(_inline(child.get('content')))
        elif child_type == f'{kind}_body' or (kind == 'code' and child_type == 'algorithm_body'):
            if 'bbox' in child and child['bbox'] != box:
                raise ValueError('mineru_source_location_invalid')
            body.append(_inline(child.get('content')))
        else:
            raise ValueError('mineru_result_invalid')
    if len(body) != 1:
        raise ValueError('mineru_result_invalid')
    return captions, footnotes, body[0]


def _block_item(block, page_idx):
    block = _mapping(block)
    kind, content = block.get('type'), block.get('content', '')
    if not isinstance(kind, str):
        raise ValueError('mineru_result_invalid')
    box = _sequence(block.get('bbox'))
    if (len(box) != 4 or any(type(value) not in (int, float) or not math.isfinite(value)
                             or not 0 <= value <= 1 for value in box)
            or box[0] >= box[2] or box[1] >= box[3]):
        raise ValueError('mineru_source_location_invalid')
    item = {'type': kind, 'page_idx': page_idx, 'bbox': [value * 1000 for value in box]}
    if block.get('continues_prev') is True:
        item['continues_prev'] = True
    if kind in _HEADINGS:
        item.update(type='text', text=_inline(content), text_level=block.get('level', 1))
    elif kind in _TEXT_BLOCKS:
        item['text'] = _inline(content)
    elif kind in {'list', 'index'}:
        item['list_items'] = list(_list_items(content, indexed=kind == 'index'))
    elif kind in {'image', 'table', 'chart', 'code'}:
        captions, footnotes, body = _visual_content(kind, content, box)
        prefix = 'img' if kind == 'image' else kind
        item[f'{prefix}_caption'] = captions
        item[f'{prefix}_footnote'] = footnotes
        if kind != 'image':
            item['content' if kind == 'chart' else f'{kind}_body'] = body
    return item


def local_result_items(document, source_pages):
    """Keep physical-page boxes and table fragments from MiddleJson before any rendering."""
    pages, frames = local_document_pages(document, len(source_pages))
    items, blank_pages = [], set()
    for page, frame, source in zip(pages, frames, source_pages):
        for axis in ('width', 'height'):
            size = frame.get(f'{axis}_pt')
            if (type(size) not in (int, float) or not math.isfinite(size)
                    or size <= 0 or abs(size - source[axis]) >= 1):
                raise ValueError('mineru_layout_invalid')
        page_idx = page['page_idx']
        blocks = _sequence(page.get('blocks', []))
        if not blocks:
            blank_pages.add(page_idx)
        items.extend(_block_item(block, page_idx) for block in blocks)
    return items, blank_pages
