"""Convert a bounded MinerU result bundle into local PDF evidence.

No networking or credentials belong in this module. The trusted parent supplies
an archive containing exactly source.pdf and result.zip; the parser reads only
selected JSON members, never follows image paths and never extracts an archive.
"""
from __future__ import annotations

from dataclasses import replace
from html.parser import HTMLParser
from io import BufferedReader, BytesIO, RawIOBase
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import stat
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from django.conf import settings

from .chunks import EvidenceChunk
from .mineru_local_result import (LOCAL_EXTRACTION, LOCAL_PARSER_VERSION, LOCAL_RESULT_MEMBER,
                                  local_document_pages, local_result_items)
from .pdf_geometry import (CROP_COORDINATE_SPACE, CROP_RENDER_VERSION,
                           MEDIA_RENDER_VERSION, source_page_frame)
from .safety import enforce_archive_budget, pdf_risk_flags, text_risk_flags, unicode_record
from .tokenization import text_size


DOCX_MAX_OCR_PAGES = 2000
DOCX_MAX_OCR_PARTS = 20
DOCX_MAX_DERIVED_BYTES = 2 * 1024 ** 3


def _docx_source_bound(docx_source_sha256):
    # The parent sets this only after checking the Word snapshot. Never read
    # an opt-in flag from a provider result, a PDF or the archive manifest.
    if docx_source_sha256 is None:
        return False
    if (not isinstance(docx_source_sha256, str) or len(docx_source_sha256) != 64
            or any(ch not in '0123456789abcdef' for ch in docx_source_sha256)):
        raise ValueError('mineru_job_stale')
    return True


def inspect_pdf_source(source, *, docx_source_sha256=None):
    """Read only the original page geometry and active-content metadata."""
    docx = _docx_source_bound(docx_source_sha256)
    if docx and isinstance(source, (str, Path)):
        # PdfReader otherwise copies a path's complete contents to BytesIO.
        with Path(source).open('rb') as stream:
            return inspect_pdf_source(stream, docx_source_sha256=docx_source_sha256)
    try:
        import pypdf
        from pypdf.errors import PdfReadError
    except ImportError:
        raise ValueError('pdf_backend_unavailable') from None
    try:
        from .pdf_input import read_pdf_source
        reader, flags, repaired, repaired_resources = read_pdf_source(source)
        count = len(reader.pages)
        maximum = DOCX_MAX_OCR_PAGES if docx else getattr(settings, 'MCP_RAG_MAX_PDF_PAGES', 500)
        if not 0 < count <= maximum:
            raise ValueError('pdf_page_limit')
        labels = reader.page_labels
        pages = []
        frames = []
        needs_frame = False
        for index, page in enumerate(reader.pages):
            frame = source_page_frame(page)
            media, crop = frame['media_box_pdf'], frame['crop_box_pdf']
            if page.get('/UserUnit', 1) != 1:
                raise ValueError('mineru_geometry_unsupported')
            needs_frame |= frame['rotation'] != 0 or media[:2] != [0, 0] or crop != media
            frames.append(frame)
            if frame['width'] * frame['height'] > getattr(settings, 'MCP_RAG_MAX_PDF_PIXELS', 20_000_000):
                raise ValueError('pdf_pixel_limit')
            pages.append({'page': index + 1, 'page_label': labels[index] if index < len(labels) else None,
                'printed_page_label': None, 'width': frame['width'], 'height': frame['height'],
                'coordinate_origin': [0, 0], 'media_box': media, 'crop_box': crop,
                'rotation': frame['rotation'], 'routes': ['ocr_pending'], 'quality_flags': []})
        if needs_frame:
            for page, frame in zip(pages, frames):
                page['frame'] = frame
        return [], flags, {'schema_version': 'pdf_evidence/v1', 'parser': 'pdf_metadata',
            'parser_version': f'pypdf-{pypdf.__version__}-source-metadata-v2',
            'render_version': CROP_RENDER_VERSION if needs_frame else MEDIA_RENDER_VERSION,
            **({'coordinate_space': CROP_COORDINATE_SPACE,
                'source_frame_version': 'pdf-visible-frame/v1'} if needs_frame else {}),
            'source_encrypted': reader.is_encrypted, 'source_navigation_repairs': repaired,
            'source_resource_repairs': repaired_resources,
            'page_count': count, 'pages': pages,
            'incomplete_pages': list(range(1, count + 1))}
    except (PdfReadError, OSError, KeyError, TypeError, OverflowError) as error:
        raise ValueError('pdf_invalid') from error


def _checked_members(archive, *, max_expanded_bytes=None):
    enforce_archive_budget(archive, max_expanded_bytes=max_expanded_bytes)
    members = {}
    seen = set()
    for member in archive.infolist():
        name = member.filename
        path = PurePosixPath(name)
        normalized = str(path).casefold()
        if (not name or '\\' in member.orig_filename or ':' in name or '\x00' in member.orig_filename
                or path.is_absolute() or '..' in path.parts
                or any(part in {'', '.'} for part in name.rstrip('/').split('/'))
                or normalized in seen
                or stat.S_ISLNK(member.external_attr >> 16)):
            raise ValueError('mineru_unsafe_archive')
        seen.add(normalized)
        if not member.is_dir():
            members[name] = member
    return members


def _unique_fields(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError('mineru_duplicate_json_field')
        result[name] = value
    return result


def _load_json(archive, member):
    # Transport output is capped at the same limit used by the trusted parent.
    if member.file_size > min(getattr(settings, 'MCP_RAG_PARSE_OUTPUT_BYTES', 64 * 1024 * 1024),
                              64 * 1024 * 1024):
        raise ValueError('mineru_json_limit')
    try:
        return json.loads(archive.read(member).decode('utf-8-sig'),
                          object_pairs_hook=_unique_fields)
    except (UnicodeError, RecursionError) as error:
        raise ValueError('mineru_result_invalid') from error


def _finite_numbers(values, length):
    return (isinstance(values, (list, tuple)) and len(values) == length
            and all(type(value) in (int, float) and math.isfinite(value)
                    for value in values))


class _TableText(HTMLParser):
    """Keep table values/spans while dropping active elements and attributes."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.cells = []
        self.row = None
        self.cell = None
        self.suppressed = []

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style', 'iframe', 'object', 'svg', 'math', 'template'}:
            self.suppressed.append(tag)
        if self.suppressed:
            return
        if tag == 'tr':
            if self.row is not None:
                raise ValueError('mineru_table_invalid')
            self.row = []
        elif tag in {'td', 'th'}:
            if self.row is None or self.cell is not None:
                raise ValueError('mineru_table_invalid')
            attributes = dict(attrs)
            try:
                rowspan = int(attributes.get('rowspan', '1'))
                colspan = int(attributes.get('colspan', '1'))
            except (TypeError, ValueError) as error:
                raise ValueError('mineru_table_invalid') from error
            if not 1 <= rowspan <= 1000 or not 1 <= colspan <= 1000:
                raise ValueError('mineru_table_invalid')
            self.cell = {'row': len(self.rows) + 1, 'column': len(self.row) + 1,
                         'rowspan': rowspan, 'colspan': colspan, 'text': ''}
        elif tag == 'br' and self.cell is not None:
            self.cell['text'] += '\n'

    def handle_endtag(self, tag):
        if self.suppressed:
            if tag == self.suppressed[-1]:
                self.suppressed.pop()
            return
        if tag in {'td', 'th'} and self.cell is not None:
            self.cell['text'] = self.cell['text'].strip()
            self.row.append(self.cell['text'])
            self.cells.append(self.cell)
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            if self.cell is not None:
                raise ValueError('mineru_table_invalid')
            self.rows.append(self.row)
            self.row = None

    def handle_data(self, data):
        if not self.suppressed and self.cell is not None:
            self.cell['text'] += data


def _strings(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return '\n'.join(item.strip() for item in value if item.strip())
    raise ValueError('mineru_text_invalid')


def _content(item, chunk_id, *, local=False):
    kind = item.get('type')
    # `ref_text` is the official type for reference entries (e.g. the standards
    # a regulation incorporates); they are ordinary evidence text.
    if kind in {'text', 'title', 'equation', 'header', 'footer', 'page_number',
                'aside_text', 'page_footnote', 'ref_text'}:
        text = _strings(item.get('text', ''))
        content_kind = {'equation': 'formula', 'page_footnote': 'footnote',
                        'header': 'header', 'footer': 'footer',
                        'page_number': 'page_number', 'aside_text': 'aside_text'}.get(kind, 'paragraph')
        return text, content_kind, None, []
    if kind == 'list' or (local and kind == 'index'):
        return _strings(item.get('list_items', [])), 'list', None, []
    if kind == 'code':
        body = _strings(item.get('code_body', ''))
        caption = _strings(item.get('code_caption', []))
        footnote = _strings(item.get('code_footnote', [])) if local else ''
        return '\n'.join(part for part in (caption, body, footnote) if part), 'code', None, []
    if kind == 'table':
        body = item.get('table_body', '')
        if not isinstance(body, str):
            raise ValueError('mineru_table_invalid')
        parser = _TableText()
        parser.feed(body)
        parser.close()
        if parser.row is not None or parser.cell is not None or parser.suppressed:
            raise ValueError('mineru_table_invalid')
        text = '\n'.join(' | '.join(row) for row in parser.rows).strip()
        captions = _strings(item.get('table_caption', []))
        footnotes = _strings(item.get('table_footnote', []))
        rendered = '\n'.join(part for part in (captions, text, footnotes) if part)
        return (rendered if text else '', 'table', {'table_id': chunk_id, 'rows': parser.rows,
                'cells': parser.cells, 'caption': captions, 'footnotes': footnotes,
                'cell_location': 'unavailable', 'cell_column_semantics': 'source_cell_ordinal'},
                ['mineru_table_review_required'])
    if kind == 'image':
        caption = _strings(item.get('img_caption', []))
        footnote = _strings(item.get('img_footnote', []))
        return ('\n'.join(part for part in (caption, footnote) if part),
                'figure_caption', None, ['visual_review_required'])
    if kind == 'chart':
        # Official VLM charts carry their own caption/content, not img_caption.
        # Preserve only the provider text; never infer data points from pixels.
        caption = _strings(item.get('chart_caption', []))
        content = _strings(item.get('content', ''))
        footnote = _strings(item.get('chart_footnote', []))
        return ('\n'.join(part for part in (caption, content, footnote) if part),
                'figure_caption', None, ['visual_review_required'])
    return '', 'paragraph', None, ['mineru_unsupported_content']


def _layout_tables(item):
    """Table HTML/box as printed on this physical page, before cross-page merging."""
    tables = []
    for block in item.get('preproc_blocks') or []:
        if not isinstance(block, dict) or block.get('type') != 'table':
            continue
        bodies = [span.get('html') for child in block.get('blocks') or []
                  if isinstance(child, dict) and child.get('type') == 'table_body'
                  for line in child.get('lines') or [] if isinstance(line, dict)
                  for span in line.get('spans') or []
                  if isinstance(span, dict) and span.get('type') == 'table']
        if len(bodies) != 1 or not isinstance(bodies[0], str) or not _finite_numbers(block.get('bbox'), 4):
            raise ValueError('mineru_layout_invalid')
        tables.append((tuple(block['bbox']), bodies[0]))
    return tables


def _layout_pages(archive, members, pages):
    """Return blank pages, per-page tables and their provider coordinate frames."""
    names = [name for name in members if (PurePosixPath(name).name in {'middle.json', 'layout.json'}
             or name.endswith(('_middle.json', '_layout.json')))]
    if not names:
        return set(), {}, {}
    blank_pages = None
    tables = None
    page_sizes = None
    for name in names:
        value = _load_json(archive, members[name])
        info = value.get('pdf_info') if isinstance(value, dict) else None
        if not isinstance(info, list) or len(info) != len(pages):
            raise ValueError('mineru_layout_invalid')
        current = set()
        current_blank = set()
        current_tables = {}
        current_sizes = {}
        for item in info:
            index = item.get('page_idx') if isinstance(item, dict) else None
            size = item.get('page_size') if isinstance(item, dict) else None
            if (type(index) is not int or not 0 <= index < len(pages) or index in current
                    or not _finite_numbers(size, 2)
                    or any(value <= 0 for value in size)
                    # MinerU reports whole points, truncated (595.28 x 396.85 -> [595, 396]).
                    or any(abs(actual - expected) >= 1 for actual, expected in
                           zip(size, (pages[index]['width'], pages[index]['height'])))):
                raise ValueError('mineru_layout_invalid')
            current.add(index)
            current_sizes[index] = tuple(size)
            if page_tables := _layout_tables(item):
                current_tables[index] = page_tables
            if (item.get('para_blocks') == []
                    and item.get('discarded_blocks', []) == []
                    and item.get('preproc_blocks', []) == []):
                current_blank.add(index)
        blank_pages = current_blank if blank_pages is None else blank_pages & current_blank
        if (tables is not None and tables != current_tables
                or page_sizes is not None and page_sizes != current_sizes):
            raise ValueError('mineru_layout_invalid')
        tables = current_tables
        page_sizes = current_sizes
    return blank_pages or set(), tables, page_sizes


def _page_table(item, page, layout_tables, layout_size):
    """Match a content-list table to its same-page layout block by provider box."""
    width, height = layout_size
    matches = [(bbox, html) for bbox, html in layout_tables
               if all(abs(value * 1000 / scale - expected) <= 1 for value, scale, expected
                      in zip(bbox, (width, height, width, height), item['bbox']))]
    if len(matches) > 1:
        raise ValueError('mineru_layout_invalid')
    if not matches:
        return item, None
    bbox, html = matches[0]
    # Match in the provider's declared frame, then locate in the original PDF.
    width, height = page['width'], page['height']
    return ({**item, 'table_body': html},
            [round(value / scale, 6) for value, scale in zip(bbox, (width, height, width, height))])


def _text_windows(chunk, size, overlap, tokenizer, *, source_offset=0, parent_id=None, id_prefix=None):
    """Retain exact adapted-text slices and the provider's unchanged block box."""
    from .pai_chunking import source_spans
    windows = source_spans(chunk.text, size, overlap, tokenizer, source_id=chunk.chunk_id,
        metadata={'source_block_id': chunk.locator['source_block_id'],
                  'page': chunk.locator['page'], 'version_id': chunk.version_id})
    chunks = []
    for number, (start, end) in enumerate(windows, 1):
        text = chunk.text[start:end]
        start += len(text) - len(text.lstrip())
        text = text.strip()
        if text:
            chunks.append(replace(chunk, chunk_id=f'{id_prefix or chunk.chunk_id}:{number}', text=text,
                parent_id=parent_id, content_kind='child' if parent_id else chunk.content_kind,
                locator={**chunk.locator, 'text_start': start + source_offset,
                         'text_end': start + source_offset + len(text)}))
    return chunks


def _configured_chunks(chunk, config):
    size, overlap = config.get('chunk_size', 2000), config.get('chunk_overlap', 0)
    chunk = replace(chunk, locator={**chunk.locator, 'source_block_id': chunk.chunk_id,
        'source_content_kind': chunk.content_kind, 'source_block_text_length': len(chunk.text),
        'text_offset_basis': 'mineru_adapted_block', 'bbox_precision': 'provider_block',
        'text_start': 0, 'text_end': len(chunk.text)})
    # MinerU supplies no reliable cell/word boxes. Keep structural
    # blocks intact; split them only after a source-preserving row contract exists.
    if (chunk.content_kind not in {'paragraph', 'heading', 'footnote', 'header', 'footer', 'aside_text'}
            or text_size(chunk.text, config) <= size):
        return [chunk]
    tokenizer = config.get('_tokenizer')
    parent_size = config.get('parent_chunk_size')
    if parent_size is None:
        return _text_windows(chunk, size, overlap, tokenizer)
    parents = [replace(parent, content_kind='parent') for parent in
               _text_windows(chunk, parent_size, 0, tokenizer, id_prefix=f'{chunk.chunk_id}:parent')]
    children = [child for parent in parents for child in _text_windows(parent, size, overlap, tokenizer,
        source_offset=parent.locator['text_start'], parent_id=parent.chunk_id, id_prefix=f'{parent.chunk_id}:child')]
    return parents + children


def _adapt_result(result_bytes, version_id, source_chunks, source_flags, record, *, config=None):
    config = config or {}
    chunks = []
    flags = set(source_flags) - {'ocr_required', 'empty_content'}
    flags.add('mineru_review_required')
    pages = record['pages']
    completed = set()
    incomplete = set()
    empty_text_blocks = 0
    uncaptioned_figures = 0
    headings = {}
    with ZipFile(BytesIO(result_bytes)) as archive:
        members = _checked_members(archive)
        names = [name for name in members if PurePosixPath(name).name == 'content_list.json'
                 or name.endswith('_content_list.json')]
        local = LOCAL_RESULT_MEMBER in members
        if local:
            if names:
                raise ValueError('mineru_content_schema_unsupported')
            items, blank_pages = local_result_items(_load_json(archive, members[LOCAL_RESULT_MEMBER]), pages)
            layout_tables, layout_sizes = {}, {}
        else:
            if len(names) != 1:
                raise ValueError('mineru_content_schema_unsupported')
            items = _load_json(archive, members[names[0]])
            if not isinstance(items, list):
                raise ValueError('mineru_content_schema_unsupported')
            blank_pages, layout_tables, layout_sizes = _layout_pages(archive, members, pages)
        for number, item in enumerate(items, 1):
            index = item.get('page_idx') if isinstance(item, dict) else None
            box = item.get('bbox') if isinstance(item, dict) else None
            if (type(index) is not int or not 0 <= index < len(pages)
                    or not _finite_numbers(box, 4)
                    or not 0 <= box[0] < box[2] <= 1000
                    or not 0 <= box[1] < box[3] <= 1000):
                raise ValueError('mineru_source_location_invalid')
            page = pages[index]
            chunk_id = f'{version_id}:mineru:p{index + 1}:b{number}'
            # Cross-page merging moves continuation rows into the first page's
            # HTML; the same call's layout keeps each page's own rows and box.
            page_box = None
            if item.get('type') == 'table' and index in layout_tables:
                item, page_box = _page_table(item, page, layout_tables[index], layout_sizes[index])
            text, kind, table, item_flags = _content(item, chunk_id, local=local)
            flags.update(item_flags)
            if not text:
                # An empty provider text block carries no content to lose; an
                # empty table/list placeholder means content is missing.
                if item.get('type') in {'text', 'title'}:
                    empty_text_blocks += 1
                elif item.get('type') in {'image', 'chart'}:
                    # A figure without a caption has no text to lose; its
                    # visual_review_required flag already holds the page for review.
                    uncaptioned_figures += 1
                else:
                    incomplete.add(index)
                continue
            completed.add(index)
            span = {'page': index + 1, 'page_label': page['page_label'],
                    'printed_page_label': None,
                    'bbox': page_box or [round(value / 1000, 6) for value in box]}
            locator = {'page': index + 1, 'page_label': page['page_label'],
                       'source_spans': [span],
                       'extraction': LOCAL_EXTRACTION if local else 'mineru_legacy_content_list'}
            if page_box:
                locator['table_source'] = 'mineru_layout_preproc_page'
            if local and item.get('continues_prev') is True:
                locator['provider_continues_previous'] = True
            if table is not None and local:
                locator['table_source'] = 'mineru_docvortex_physical_page'
            level = item.get('text_level', 1 if item.get('type') == 'title' else 0)
            if type(level) is not int or not 0 <= level <= 32:
                raise ValueError('mineru_heading_invalid')
            if item.get('type') in {'text', 'title'} and level:
                headings = {key: value for key, value in headings.items() if key < level}
                headings[level] = text
                locator['text_level'] = level
                kind = 'heading'
            if kind == 'figure_caption':
                locator['representation'] = 'derived_image_caption'
            if local and item.get('type') == 'index':
                locator['representation'] = 'document_index'
            if table is not None:
                locator['table_id'] = chunk_id
            chunk = EvidenceChunk(chunk_id, version_id, text, locator,
                content_kind=kind, source_spans=[span], table_data=table, table_id=chunk_id if table else None,
                section_path=[headings[key] for key in sorted(headings)])
            configured = _configured_chunks(chunk, config)
            if len(configured) == 1 and configured[0].content_kind not in {'parent', 'child'} \
                    and text_size(configured[0].text, config) > config.get('chunk_size', 2000):
                flags.add('mineru_structural_block_exceeds_chunk_size')
            chunks.extend(configured)
        table_pages = {chunk.locator['page'] for chunk in chunks if chunk.content_kind == 'table'}
        for index, page in enumerate(pages):
            original_routes = page['routes']
            page['source_routes'] = list(original_routes)
            page['source_quality_flags'] = list(page['quality_flags'])
            page['quality_flags'] = [flag for flag in page['quality_flags']
                                     if flag not in {'ocr_required', 'page_parse_failed'}]
            page['quality_flags'].append('mineru_review_required')
            if index in incomplete or index not in completed and index not in blank_pages:
                page['routes'] = ['failed']
                page['quality_flags'].append('mineru_page_coverage_incomplete')
                flags.add('mineru_page_coverage_incomplete')
            elif index not in completed:
                page['routes'] = ['blank']
            else:
                page['routes'] = ['ocr']
                if index + 1 in table_pages:
                    page['routes'].append('table')
    if not chunks:
        flags.add('empty_content')
    # No native text is extracted to fill or validate provider content.
    record['source_unicode_record'] = {'status': 'not_inspected', 'reason': 'no_native_text_extraction'}
    record['source_quality_flags'] = source_flags
    from .pai_chunking import PAI_CHUNKER_REVISION
    record.update({'parser': 'mineru', 'parser_version': (LOCAL_PARSER_VERSION if local else
                                                         'mineru-cloud-pai-markdown-chunks-v4'),
                   'chunking': {'component': 'PAI-RAG MarkdownNodeParser',
                                'revision': PAI_CHUNKER_REVISION,
                                'source_mapping': 'exact_adapted_block_slices'},
                   'source_parser_version': record['parser_version'],
                   'incomplete_pages': [page['page'] for page in pages if 'failed' in page['routes']],
                   'empty_text_blocks': empty_text_blocks, 'uncaptioned_figures': uncaptioned_figures,
                   **unicode_record(chunks)})
    flags.update(text_risk_flags(chunks))
    return chunks, sorted(flags), record


def _merge_part_results(archive, members, manifest, page_count, *, docx_source_sha256=None):
    """Concatenate same-call provider structures; only page indices are offset."""
    docx = _docx_source_bound(docx_source_sha256)
    part_limit = DOCX_MAX_OCR_PARTS if docx else 5
    if (not isinstance(manifest, dict) or set(manifest) != {'schema', 'parts'}
            or manifest['schema'] != 'mineru-parts/v1' or not isinstance(manifest['parts'], list)
            or not 1 <= len(manifest['parts']) <= min(part_limit, page_count)
            or docx and page_count > DOCX_MAX_OCR_PAGES):
        raise ValueError('mineru_part_manifest_invalid')
    content, layout = [], []
    local_middle = None
    have_layout = True
    expected = 1
    for number, part in enumerate(manifest['parts'], 1):
        name = f'result-{number:04d}.zip'
        if (not isinstance(part, dict) or set(part) != {'number', 'page_start', 'page_count', 'sha256', 'size'}
                or type(part['number']) is not int or part['number'] != number
                or type(part['page_start']) is not int or part['page_start'] != expected
                or type(part['page_count']) is not int or not 1 <= part['page_count'] <= 600
                or expected + part['page_count'] - 1 > page_count
                or not isinstance(part['sha256'], str) or len(part['sha256']) != 64
                or any(value not in '0123456789abcdef' for value in part['sha256'])
                or type(part['size']) is not int or not 0 < part['size'] <= 200_000_000
                or name not in members or members[name].file_size > 64 * 1024 * 1024):
            raise ValueError('mineru_part_manifest_invalid')
        with ZipFile(BytesIO(archive.read(members[name]))) as result:
            result_members = _checked_members(result)
            names = [key for key in result_members if PurePosixPath(key).name == 'content_list.json'
                     or key.endswith('_content_list.json')]
            if LOCAL_RESULT_MEMBER in result_members:
                if names or (local_middle is None and number != 1):
                    raise ValueError('mineru_content_schema_unsupported')
                document = _load_json(result, result_members[LOCAL_RESULT_MEMBER])
                local_pages, local_frames = local_document_pages(document, part['page_count'])
                if local_middle is None:
                    local_middle = document
                    local_middle['pages'] = []
                    local_middle['metadata']['document']['page_count'] = page_count
                    local_middle['extensions']['docvortex_layout']['pages'] = []
                local_middle['pages'].extend(
                    {**page, 'page_idx': page['page_idx'] + expected - 1} for page in local_pages)
                local_middle['extensions']['docvortex_layout']['pages'].extend(
                    {**frame, 'page_idx': frame['page_idx'] + expected - 1} for frame in local_frames)
                expected += part['page_count']
                continue
            if local_middle is not None:
                raise ValueError('mineru_content_schema_unsupported')
            if len(names) != 1:
                raise ValueError('mineru_content_schema_unsupported')
            items = _load_json(result, result_members[names[0]])
            if not isinstance(items, list):
                raise ValueError('mineru_content_schema_unsupported')
            for item in items:
                index = item.get('page_idx') if isinstance(item, dict) else None
                if type(index) is not int or not 0 <= index < part['page_count']:
                    raise ValueError('mineru_source_location_invalid')
                content.append({**item, 'page_idx': index + expected - 1})
            layout_names = [key for key in result_members if PurePosixPath(key).name in {'middle.json', 'layout.json'}
                            or key.endswith(('_middle.json', '_layout.json'))]
            if not layout_names:
                have_layout = False
            else:
                # The SDK adapter retains exactly its same-call layout file.
                if len(layout_names) != 1:
                    raise ValueError('mineru_layout_invalid')
                document = _load_json(result, result_members[layout_names[0]])
                info = document.get('pdf_info') if isinstance(document, dict) else None
                if not isinstance(info, list) or len(info) != part['page_count']:
                    raise ValueError('mineru_layout_invalid')
                for page in info:
                    index = page.get('page_idx') if isinstance(page, dict) else None
                    if type(index) is not int or not 0 <= index < part['page_count']:
                        raise ValueError('mineru_layout_invalid')
                    layout.append({**page, 'page_idx': index + expected - 1})
        expected += part['page_count']
    if expected != page_count + 1 or set(members) != {'source.pdf', 'parts.json', *(
            ['source-page-tiles.json'] if 'source-page-tiles.json' in members else []), *(
            f'result-{number:04d}.zip' for number in range(1, len(manifest['parts']) + 1))}:
        raise ValueError('mineru_part_manifest_invalid')
    merged = BytesIO()
    with ZipFile(merged, 'w') as result:
        if local_middle is not None:
            result.writestr(LOCAL_RESULT_MEMBER, json.dumps(local_middle, ensure_ascii=False))
        else:
            result.writestr('content_list.json', json.dumps(content, ensure_ascii=False))
            if have_layout:
                result.writestr('layout.json', json.dumps({'pdf_info': layout}, ensure_ascii=False))
    return merged.getvalue()


class _StoredPdfView(RawIOBase):
    """Bound pypdf seeks to a CRC-checked, uncompressed member, including on Python 3.12."""

    def __init__(self, stream, offset, size):
        self.stream = stream
        self.offset = offset
        self.size = size
        self.seek(0)

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.stream.tell() - self.offset

    def seek(self, offset, whence=0):
        if whence == 1:
            offset += self.tell()
        elif whence == 2:
            offset += self.size
        elif whence != 0:
            raise ValueError('invalid seek mode')
        if not 0 <= offset <= self.size:
            raise OSError('seek outside source.pdf')
        self.stream.seek(self.offset + offset)
        return offset

    def readinto(self, buffer):
        remaining = self.size - self.tell()
        if not 0 <= remaining <= self.size:
            raise OSError('read outside source.pdf')
        return self.stream.readinto(memoryview(buffer)[:remaining])


def parse_mineru_result(bundle_path, version_id, *, config=None, docx_source_sha256=None):
    """Read an offline parent-built bundle and return chunks, flags, record."""
    if type(version_id) is not int or version_id < 1:
        raise ValueError('mineru_version_invalid')
    path = Path(bundle_path)
    docx = _docx_source_bound(docx_source_sha256)
    source_limit = (DOCX_MAX_DERIVED_BYTES if docx else
                    min(getattr(settings, 'MCP_RAG_PARSE_INPUT_BYTES', 32 * 1024 * 1024), 200_000_000))
    result_limit = 64 * 1024 * 1024
    bundle_limit = source_limit + (DOCX_MAX_OCR_PARTS if docx else 5) * result_limit + 1024 * 1024
    if path.stat().st_size > bundle_limit:
        raise ValueError('mineru_input_limit')
    try:
        with path.open('rb') as bundle, ZipFile(bundle) as archive:
            # Only the supervised outer bundle contains the large local
            # derivative. Provider ZIPs retain all their archive limits.
            members = _checked_members(archive, max_expanded_bytes=bundle_limit if docx else None)
            if 'source.pdf' not in members:
                raise ValueError('mineru_bundle_invalid')
            if members['source.pdf'].file_size > source_limit:
                raise ValueError('mineru_input_limit')
            if docx:
                member = members['source.pdf']
                if ('parts.json' not in members or member.compress_type != ZIP_STORED
                        or member.compress_size != member.file_size):
                    raise ValueError('mineru_bundle_invalid')
                # ZipFile validates the local header and CRC. No concurrent
                # archive reads while the bounded view owns the file cursor.
                with archive.open(member) as entry:
                    start = bundle.tell()
                    source_digest = hashlib.file_digest(entry, 'sha256').hexdigest()
                    if bundle.tell() - start != member.file_size:
                        raise ValueError('mineru_bundle_invalid')
                with BufferedReader(_StoredPdfView(bundle, start, member.file_size)) as source:
                    chunks, flags, record = inspect_pdf_source(source, docx_source_sha256=docx_source_sha256)
            else:
                source_bytes = archive.read(members['source.pdf'])
                source_digest = hashlib.sha256(source_bytes).hexdigest()
                chunks, flags, record = inspect_pdf_source(BytesIO(source_bytes))
            if set(members) == {'source.pdf', 'result.zip'}:
                if (record.get('source_frame_version') or record.get('source_encrypted')
                        or record.get('source_navigation_repairs') or record.get('source_resource_repairs')):
                    # A legacy direct result cannot prove that the provider
                    # saw the normalized visible frame used by these sources.
                    raise ValueError('mineru_geometry_unsupported')
                if members['result.zip'].file_size > result_limit:
                    raise ValueError('mineru_input_limit')
                result_bytes = archive.read(members['result.zip'])
            elif 'parts.json' in members:
                tiles = None
                if 'source-page-tiles.json' in members:
                    from .pdf_tiles import page_tiles
                    tile_record = _load_json(archive, members['source-page-tiles.json'])
                    tiles = page_tiles(record['pages'], max_pages=DOCX_MAX_OCR_PAGES if docx else 1000)
                    if (tile_record != {'schema':'source-page-tiles/v1','tiles':tiles}
                            or len(tiles) == record['page_count']):
                        raise ValueError('mineru_part_manifest_invalid')
                result_bytes = _merge_part_results(archive, members,
                    _load_json(archive, members['parts.json']), len(tiles) if tiles else record['page_count'],
                    docx_source_sha256=docx_source_sha256)
            else:
                raise ValueError('mineru_bundle_invalid')
        record['source_sha256'] = source_digest
        if 'source-page-tiles.json' in members:
            from .pdf_tiles import virtual_record, remap_tiles
            adapted, flags, parsed = _adapt_result(result_bytes, version_id, [], flags,
                virtual_record(record, tiles), config=config)
            return remap_tiles(adapted, flags, parsed, record, tiles)
        return _adapt_result(result_bytes, version_id, chunks, flags, record, config=config)
    except (BadZipFile, UnicodeError, RecursionError, OverflowError) as error:
        raise ValueError('mineru_result_invalid') from error
