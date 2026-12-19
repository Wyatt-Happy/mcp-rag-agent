"""Data-only DOCX raster images through the existing official PDF OCR chain."""
from io import BytesIO
import hashlib
import json
from pathlib import Path
import posixpath
import re
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from .parsers import (_attribute, _docx_cell_text, _docx_heading_styles,
                   _docx_outline_level, _docx_property, _docx_table_nodes, _local_name)
from .safety import enforce_archive_budget, reject_unsafe_xml


def scan_docx_images(source):
    """Read embedded static image data; never follow links or OLE previews."""
    images, flags, order = [], set(), {'paragraph': {}, 'table': {}}
    with ZipFile(source) as archive:
        enforce_archive_budget(archive)
        document_xml = archive.read('word/document.xml')
        reject_unsafe_xml(document_xml)
        root = ET.fromstring(document_xml)
        body = next((node for node in root.iter() if _local_name(node.tag) == 'body'), root)
        rels = {}
        if 'word/_rels/document.xml.rels' in archive.namelist():
            relationship_xml = archive.read('word/_rels/document.xml.rels')
            reject_unsafe_xml(relationship_xml)
            rels = {node.get('Id'): node.attrib for node in ET.fromstring(relationship_xml)}
        levels, default, _ = _docx_heading_styles(archive)
        headings = []

        def paragraph_images(paragraph, locator, section, position):
            previews = {id(node) for parent in paragraph.iter()
                        if _local_name(parent.tag) == 'object' for node in parent.iter()}
            for node in paragraph.iter():
                kind = _local_name(node.tag)
                if kind not in {'blip', 'imagedata'} or id(node) in previews:
                    continue
                relation = _attribute(node, 'embed') or _attribute(node, 'id')
                if not relation:
                    flags.add('docx_image_external_or_unresolved')
                    continue
                rel = rels.get(relation, {})
                if rel.get('TargetMode') == 'External':
                    flags.add('docx_image_external_or_unresolved')
                    continue
                target = posixpath.normpath(posixpath.join('word', rel.get('Target', '')))
                if (not rel.get('Type', '').endswith('/image') or not target.startswith('word/')
                        or target not in archive.namelist()):
                    flags.add('docx_image_external_or_unresolved')
                    continue
                if Path(target).suffix.lower() not in {'.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.gif', '.webp'}:
                    flags.add('docx_image_format_unprocessed')
                    continue
                # Repeated references need separate locators, not separate buffers.
                if target not in media:
                    data = archive.read(target)
                    media[target] = (data, hashlib.sha256(data).hexdigest())
                data, digest = media[target]
                images.append({'locator': {**locator, 'source_part': 'word/document.xml',
                    'relationship_id': relation, 'image_part': target,
                    'image_sha256': digest},
                    'section': list(section), 'order': [*position, len(images) + 1], '_data': data})

        def table_images(table, table_index, path, section, position):
            for row_index, row in enumerate(_docx_table_nodes(table, 'tr'), 1):
                for cell_index, cell in enumerate(_docx_table_nodes(row, 'tc'), 1):
                    for paragraph_index, paragraph in enumerate(_docx_table_nodes(cell, 'p'), 1):
                        paragraph_images(paragraph, {'section': f'table-{path}', 'table': table_index,
                            'table_path': path, 'row': row_index, 'cell': cell_index,
                            'cell_paragraph': paragraph_index}, section,
                            [*position, row_index, cell_index, paragraph_index])
                    for child_index, child in enumerate(_docx_table_nodes(cell, 'tbl'), 1):
                        table_images(child, table_index, f'{path}/r{row_index}/c{cell_index}/t{child_index}',
                            section, [*position, row_index, cell_index, child_index])

        media = {}
        paragraph_index = table_index = 0
        for body_order, node in enumerate(_docx_table_nodes(body, ('p', 'tbl')), 1):
            if _local_name(node.tag) == 'p':
                paragraph_index += 1
                order['paragraph'][str(paragraph_index)] = body_order
                properties = _docx_property(node, 'pPr')
                try:
                    level = _docx_outline_level(properties)
                except ValueError:
                    level = 9
                    headings.clear()
                if level is None:
                    level = levels.get(_attribute(_docx_property(properties, 'pStyle'), 'val'), default)
                if level is None:
                    level = 9
                    headings.clear()
                text = _docx_cell_text(node).strip()
                if level < 9 and text:
                    while headings and headings[-1][0] >= level:
                        headings.pop()
                    headings.append((level, text))
                paragraph_images(node, {'section': f'paragraph-{paragraph_index}', 'paragraph': paragraph_index},
                    [text for _, text in headings], [body_order, 0, 0, 0])
            else:
                table_index += 1
                order['table'][str(table_index)] = body_order
                table_images(node, table_index, str(table_index), [text for _, text in headings], [body_order])
    return images, sorted(flags), order


def _physical_pages(images, reuse):
    """Require a stable first occurrence for every PDF page and every duplicate."""
    pages, known = [], {}
    for row in images:
        key = row['locator']['image_sha256']
        if not reuse or key not in known:
            pages.append(row)
            known[key] = len(pages)
        number = known[key]
        if (type(row['page']) is not int or row['page'] != number
                or any(row[k] != pages[number - 1][k] for k in ('width', 'height'))):
            raise ValueError('docx_image_manifest_mismatch')
    return pages


def _encode_raster(data):
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(BytesIO(data)) as raster:
            if getattr(raster, 'n_frames', 1) != 1:
                return 'docx_image_animation_unprocessed', None
            raster.load()
            rgb = Image.new('RGB', raster.size, 'white')
            rgba = raster.convert('RGBA')
            rgb.paste(rgba, mask=rgba.getchannel('A'))
            output = BytesIO()
            rgb.save(output, 'PDF', resolution=72.0, quality=100, subsampling=0)
            output.seek(0)
            return None, (output, raster.width, raster.height)
    except (UnidentifiedImageError, OSError) as error:
        return 'docx_image_decode_failed', type(error).__name__


def _encoded_pages(images, reuse, workers):
    """Bound parallel decodes to 32 MP in the isolated Linux parser, never the web worker."""
    from collections import deque
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context
    import sys
    from PIL import Image

    pool = None
    if workers > 1 and len(images) >= 32 and sys.platform == 'linux':
        try:
            Image.init()
            pool = ProcessPoolExecutor(max_workers=workers, mp_context=get_context('fork'))
        except (OSError, RuntimeError):
            pass
    pending = deque()
    seen = set()
    emitted = 0
    pixels = 0
    try:
        if pool:
            for image in images:
                key = image['locator']['image_sha256']
                duplicate = reuse and key in seen
                area = 0
                if not duplicate:
                    try:
                        with Image.open(BytesIO(image['_data'])) as header:
                            area = header.width * header.height
                    except OSError:
                        area = 0  # The codec records the original failure for this image.
                while pending and (len(pending) >= workers or pixels + area > 32_000_000):
                    future, done = pending.popleft()
                    yield future.result() if future else None
                    pixels -= done
                    emitted += 1
                seen.add(key)
                if area > 32_000_000:
                    yield _encode_raster(image['_data'])
                    emitted += 1
                    continue
                pending.append((None if duplicate else pool.submit(_encode_raster, image['_data']), area))
                pixels += area
            while pending:
                future, _ = pending.popleft()
                yield future.result() if future else None
                emitted += 1
    except (OSError, RuntimeError):
        # A failed local pool has no side effects. Resume at the first unwritten page.
        pass
    finally:
        if pool:
            pool.shutdown(wait=True, cancel_futures=True)
    if emitted < len(images):
        seen = {i['locator']['image_sha256'] for i in images[:emitted]}
        for image in images[emitted:]:
            key = image['locator']['image_sha256']
            yield None if reuse and key in seen else _encode_raster(image['_data'])
            seen.add(key)


def prepare_docx_images(source, directory, source_sha256=None, *, reuse_identical=False, workers=1):
    """Keep every occurrence, optionally rendering identical image bytes only once."""
    from pypdf import PdfWriter
    source, directory = Path(source), Path(directory)
    with source.open('rb') as handle:
        digest = hashlib.file_digest(handle, 'sha256').hexdigest()
    if source_sha256 is not None and digest != source_sha256:
        raise ValueError('source_fingerprint_changed')
    images, flags, order = scan_docx_images(source)
    directory.mkdir(parents=True, exist_ok=True)
    manifest_path, pdf = directory / 'images.json', directory / 'images.pdf'
    identities = [{key: value for key, value in image.items() if key != '_data'} for image in images]
    if manifest_path.is_file():
        cached = json.loads(manifest_path.read_text(encoding='utf-8'))
        if (cached.get('source_sha256') != digest or cached.get('source_images') != identities
                or cached.get('source_order') != order or cached.get('schema') != 'docx-image-ocr/v1'):
            raise ValueError('docx_image_manifest_mismatch')
        remaining = list(identities)
        pages = _physical_pages(cached['images'], reuse_identical)
        if cached.get('pdf_page_count', len(cached['images'])) != len(pages):
            raise ValueError('docx_image_manifest_mismatch')
        previous = 0
        for image in cached.get('images', []):
            identity = {key: value for key, value in image.items() if key not in {'page', 'width', 'height'}}
            if identity not in remaining or image['order'][-1] <= previous:
                raise ValueError('docx_image_manifest_mismatch')
            previous = image['order'][-1]
            remaining.remove(identity)
        for image in cached.get('unprocessed_images', []):
            identity = {key: value for key, value in image.items() if key != 'error_type'}
            if identity not in remaining:
                raise ValueError('docx_image_manifest_mismatch')
            remaining.remove(identity)
        if remaining:
            raise ValueError('docx_image_manifest_mismatch')
        if cached['images']:
            if not pdf.is_file():
                raise ValueError('docx_image_pdf_changed')
            with pdf.open('rb') as handle:
                if hashlib.file_digest(handle, 'sha256').hexdigest() != cached['pdf_sha256']:
                    raise ValueError('docx_image_pdf_changed')
            from pypdf import PdfReader
            rendered = PdfReader(pdf).pages
            if len(rendered) != len(pages) or any(
                    (float(page.mediabox.width), float(page.mediabox.height)) != (image['width'], image['height'])
                    for page, image in zip(rendered, pages)):
                raise ValueError('docx_image_manifest_mismatch')
        return cached
    pages, failures, rendered, errors = [], [], {}, {}
    writer = PdfWriter()
    if reuse_identical and len(images) > 2000:
        raise ValueError('mineru_file_page_limit')
    encoded = _encoded_pages(images, reuse_identical, min(workers, 12))
    for result, identity in zip(encoded, identities, strict=True):
        key = identity['locator']['image_sha256']
        if result is None:
            if key in errors:
                failures.append({**identity, **errors[key]})
            else:
                pages.append({**identity, **rendered[key]})
            continue
        flag, payload = result
        if flag:
            flags.append(flag)
            errors[key] = {'error_type': payload} if payload else {}
            failures.append({**identity, **errors[key]})
            continue
        output, width, height = payload
        writer.append(output)
        rendered[key] = {'page': len(writer.pages), 'width': width, 'height': height}
        pages.append({**identity, **rendered[key]})
    if pages:
        with tempfile.NamedTemporaryFile(dir=directory, suffix='.pdf', delete=False) as stream:
            writer.write(stream)
            temporary = Path(stream.name)
        temporary.replace(pdf)
    pdf_sha256 = None
    if pages:
        with pdf.open('rb') as handle:
            pdf_sha256 = hashlib.file_digest(handle, 'sha256').hexdigest()
    manifest = {'schema': 'docx-image-ocr/v1', 'source_sha256': digest,
        'source_images': identities, 'images': pages, 'unprocessed_images': failures,
        'pdf_page_count': len(writer.pages),
        'quality_flags': sorted(set(flags)), 'source_order': order,
        'pdf_sha256': pdf_sha256}
    temporary = manifest_path.with_suffix('.pending')
    temporary.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
    temporary.replace(manifest_path)
    return manifest


def _image_occurrences(chunks, version_id, manifest):
    """Fan out a bounded page result in source order, keeping each parent local."""
    from dataclasses import asdict
    images = manifest['images']
    count = manifest.get('pdf_page_count', len(images))
    if count == len(images):
        ids = {c.chunk_id: f'{version_id}:image:{i}' for i, c in enumerate(chunks, 1)}
        for chunk in chunks:
            page = chunk.locator.get('page')
            if type(page) is not int or not 1 <= page <= count:
                raise ValueError('docx_image_source_mismatch')
            yield chunk, images[page - 1], ids
        return
    if len(images) > 2000 or len(_physical_pages(images, True)) != count:
        raise ValueError('docx_image_manifest_mismatch')
    by_page = {}
    for chunk in chunks:
        page = chunk.locator.get('page')
        if type(page) is not int or not 1 <= page <= count:
            raise ValueError('docx_image_source_mismatch')
        by_page.setdefault(page, []).append(chunk)
    # Bound expansion even when the same very dense scan appears many times.
    sizes, offset, remaining = {}, 0, 64 * 1024**2
    for image in images:
        page = image['page']
        rows = by_page.get(page, ())
        if page not in sizes:
            sizes[page] = sum(len(json.dumps(asdict(c), ensure_ascii=False).encode()) for c in rows)
        remaining -= sizes[page]
        if remaining < 0:
            raise ValueError('parse_output_limit')
        ids = {c.chunk_id: f'{version_id}:image:{i}' for i, c in enumerate(rows, offset + 1)}
        for chunk in rows:
            yield chunk, image, ids
        offset += len(rows)


def remap_image_chunks(chunks, version_id, manifest):
    """Provider page is a derived image, never a physical Word page."""
    from .chunks import EvidenceChunk
    images = manifest['images']
    mapped, recognized = [], set()
    for chunk, image, identities in _image_occurrences(chunks, version_id, manifest):
        page = image['page']
        spans = chunk.source_spans or chunk.locator.get('source_spans', [])
        if not spans or any(span.get('page') != page for span in spans):
            raise ValueError('docx_image_source_mismatch')
        boxes = [span.get('bbox') for span in spans]
        if any(not isinstance(box, (list, tuple)) or len(box) != 4 or not all(
                type(value) in (int, float) and 0 <= value <= 1 for value in box)
                or not box[0] < box[2] or not box[1] < box[3] for box in boxes):
            raise ValueError('docx_image_source_mismatch')
        box = [min(value[0] for value in boxes), min(value[1] for value in boxes),
               max(value[2] for value in boxes), max(value[3] for value in boxes)]
        locator = {**image['locator'], 'image_bbox': list(box), 'image_bboxes': [list(value) for value in boxes],
            'image_width': image['width'], 'image_height': image['height'],
            'extraction': 'mineru_docx_raster_ocr', 'derived_pdf_page': page,
            'derived_pdf_sha256': manifest['pdf_sha256'], 'image_order': image['order']}
        # The official text block may contain inline equations rather than being
        # labelled equation. Retain only literal delimited LaTeX structures;
        # equals signs, parentheses or prices alone are not formula detection.
        latex = [match.group(1) for match in re.finditer(r'(?<!\\)\$(?!\$)(.+?)(?<!\\)\$', chunk.text, re.S)
                 if re.search(r'\\(?:frac|sqrt|overline|mathrm|begin|left|sum|int)\b|[_^]\s*\{', match.group(1))]
        if latex:
            locator['formula_sources'] = [{'format': 'mineru_image_ocr', 'latex': value,
                'image_sha256': image['locator']['image_sha256'], 'image_part': image['locator']['image_part'],
                'relationship_id': image['locator']['relationship_id']} for value in latex]
        mapped.append(EvidenceChunk(identities[chunk.chunk_id], version_id, chunk.text,
            locator, parent_id=identities.get(chunk.parent_id), content_kind=chunk.content_kind,
            source_spans=[{**locator, 'image_bbox': list(box)} for box in boxes],
            section_path=tuple(image['section']), context_header='\n'.join(image['section']),
            table_data=chunk.table_data, table_id=chunk.table_id))
        recognized.add(page)
    missing = [i for i, image in enumerate(images, 1) if image['page'] not in recognized]
    return mapped, missing


def merge_image_chunks(original, images, manifest):
    order = manifest['source_order']
    def key(chunk):
        if 'image_order' in chunk.locator:
            return tuple(chunk.locator['image_order'])
        locator = chunk.locator
        if 'paragraph' in locator:
            return (order['paragraph'].get(str(locator['paragraph']), 10**12), 0, 0, 0, 0)
        if 'table' in locator:
            return (order['table'].get(str(locator['table']), 10**12), locator.get('row_start', 0), 0, 0, 0)
        return (10**12, 0, 0, 0, 0)
    return sorted([*original, *images], key=key)
