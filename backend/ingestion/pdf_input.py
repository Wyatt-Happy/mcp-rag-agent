"""Isolated PDF geometry preparation; never extracts body text or calls a model."""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import nullcontext
from pathlib import Path
import re
import sys
import zlib


_RASTER_PAGE_KEYS = {'/Type', '/Parent', '/Contents', '/Resources', '/Rotate', '/UserUnit',
                     '/MediaBox', '/CropBox', '/TrimBox', '/BleedBox', '/ArtBox'}
_RASTER_RESOURCES = {'/ColorSpace', '/ExtGState', '/ProcSet', '/XObject'}
_RASTER_PROGRAM_LIMIT = 16 * 1024
_PDF_NUMBER = re.compile(rb'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)')
_PDF_RESOURCE_NAME = re.compile(rb'/[A-Za-z0-9._-]+')


def _raster_xobject_uses(page, resources, xobjects):
    """Prove resource use for a bounded page program limited to painting images."""
    from pypdf.generic import DictionaryObject, FloatObject, NumberObject, StreamObject

    contents = page['/Contents']
    if not isinstance(contents, StreamObject) or set(contents) - {'/Length', '/Filter'}:
        return None
    data = contents._data
    if not isinstance(data, bytes) or len(data) > _RASTER_PROGRAM_LIMIT:
        return None
    if contents.get('/Filter') == '/FlateDecode':
        decoder = zlib.decompressobj()
        data = decoder.decompress(data, _RASTER_PROGRAM_LIMIT + 1)
        if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
            return None
    elif '/Filter' in contents:
        return None
    if len(data) > _RASTER_PROGRAM_LIMIT or re.fullmatch(rb'[ \t\r\n!-~]*', data) is None:
        return None

    used = set()
    operands = []
    depth = 0
    for token in data.split():
        if token in {b'q', b'Q'}:
            depth += 1 if token == b'q' else -1
            if operands or not 0 <= depth <= 256:
                return None
        elif token == b'cm':
            if len(operands) != 6 or not all(_PDF_NUMBER.fullmatch(value) for value in operands):
                return None
        elif token in {b'Do', b'gs'}:
            if len(operands) != 1 or not _PDF_RESOURCE_NAME.fullmatch(operands[0]):
                return None
            name = operands[0].decode('ascii')
            if token == b'Do':
                image = xobjects[name]
                if (not isinstance(image, StreamObject) or image.get('/Subtype') != '/Image'
                        or '/Resources' in image):
                    return None
                used.add(name)
            else:
                states = resources['/ExtGState']
                if type(states) is not DictionaryObject:
                    return None
                state = states[name]
                if (type(state) is not DictionaryObject or set(state) - {'/Type', '/CA', '/ca'}
                        or state.get('/Type', '/ExtGState') != '/ExtGState'
                        or any(not isinstance(value, (NumberObject, FloatObject)) or not 0 <= value <= 1
                               for key, value in state.items() if key != '/Type')):
                    return None
        else:
            if len(operands) == 6 or not (_PDF_NUMBER.fullmatch(token) or _PDF_RESOURCE_NAME.fullmatch(token)):
                return None
            operands.append(token)
            continue
        operands.clear()
    return used if used and not operands and depth == 0 else None


def _repair_unused_raster_xobjects(reader):
    """Remove only free, unresolvable and unused image resources from simple pages."""
    from pypdf.errors import PdfReadError
    from pypdf.generic import DictionaryObject, IndirectObject, NameObject

    repairs = []
    count = 0
    try:
        for page in reader.pages:
            if page.indirect_reference is None:
                continue
            original = page.indirect_reference.get_object()
            if (type(original) is not DictionaryObject or original.get('/Type') != '/Page'
                    or set(original) - _RASTER_PAGE_KEYS
                    or '/Resources' not in original):
                continue
            resources = original['/Resources']
            if (type(resources) is not DictionaryObject or set(resources) - _RASTER_RESOURCES
                    or '/XObject' not in resources):
                continue
            xobjects = resources['/XObject']
            if type(xobjects) is not DictionaryObject:
                continue
            free = [key for key, ref in xobjects.items() if isinstance(ref, IndirectObject)
                    and ref.pdf is reader and reader.xref_free_entry.get(ref.generation, {}).get(ref.idnum) is True
                    and ref.idnum not in reader.xref_objStm
                    and not any(ref.idnum in active for active in reader.xref.values())]
            if not free:
                continue
            used = _raster_xobject_uses(original, resources, xobjects)
            if used is None or used.intersection(free) or count + len(free) > 16:
                return 0
            for name in free:
                try:
                    xobjects.raw_get(name).get_object()
                except PdfReadError as error:
                    if str(error) == 'Could not find object.':
                        continue
                return 0
            cleaned = DictionaryObject(resources)
            cleaned[NameObject('/XObject')] = DictionaryObject({key: value for key, value in xobjects.items()
                                                                if key not in free})
            repairs.append((original, page, cleaned))
            count += len(free)
    except (PdfReadError, KeyError, AttributeError, TypeError, ValueError, OverflowError, zlib.error):
        return 0

    # Detach both views of the page. A different owner of the old resource
    # dictionary still has all its references and must pass the full rescan.
    for original, page, cleaned in repairs:
        original[NameObject('/Resources')] = cleaned
        page[NameObject('/Resources')] = cleaned
    return count


def read_pdf_source(source):
    """Strictly inspect the original and recheck bounded non-content repairs."""
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject
    from .safety import pdf_risk_flags

    reader = PdfReader(source, strict=True)
    if reader.is_encrypted and not reader.decrypt(''):
        raise ValueError('pdf_encrypted')
    risks = pdf_risk_flags(reader)
    repaired = 0
    if risks == ['pdf_risk_inspection_incomplete']:
        pending = [(reader.trailer, False, None, None, 0)]
        seen, edges = set(), []
        visited = 0
        invalid = False
        while pending:
            node, outline, parent, key, depth = pending.pop()
            visited += 1
            if visited > 100_000 or depth > 100:
                invalid = True
                break
            if isinstance(node, IndirectObject):
                identity = (node.idnum, node.generation)
                if identity in seen:
                    continue
                try:
                    resolved = node.get_object()
                    if resolved is None:
                        raise ValueError
                except Exception:
                    if outline and isinstance(parent, DictionaryObject) and key == '/SE':
                        edges.append((parent, key))
                    else:
                        invalid = True
                    continue
                seen.add(identity)
                node = resolved
            if isinstance(node, DictionaryObject):
                pending.extend((value, outline or name == '/Outlines', node, name, depth + 1)
                               for name, value in node.items())
            elif isinstance(node, ArrayObject):
                pending.extend((value, outline, node, index, depth + 1)
                               for index, value in enumerate(node))
        if edges and not invalid:
            for parent, key in edges:
                parent.pop(key, None)
            repaired = len(edges)
            risks = pdf_risk_flags(reader)
    repaired_resources = 0
    if risks == ['pdf_risk_inspection_incomplete']:
        repaired_resources = _repair_unused_raster_xobjects(reader)
        if repaired_resources:
            risks = pdf_risk_flags(reader)
    return reader, risks, repaired, repaired_resources


class _PdfSize:
    """Count serialized objects, cross-references and trailer without storing a PDF."""

    def __init__(self):
        self.size = 0

    def write(self, data):
        self.size += len(data)
        return len(data)

    def tell(self):
        return self.size


def _raster_part(build, start, count, max_bytes):
    # A derived image page adds objects to the prefix without replacing any.
    # Try the full page allotment first, then bisect only oversized parts.
    low, high = 0, count + 1
    best = None
    while low + 1 < high:
        writer, annotated = build(start, count)
        size = _PdfSize()
        writer.write_stream(size)
        if size.tell() <= max_bytes:
            low = count
            best = writer, annotated, count
        else:
            high = count
        count = (low + high) // 2
    if best is None:
        raise ValueError('mineru_file_too_large')
    return best


def prepare_pdf_parts(source, output, *, max_pages=200, max_bytes=200_000_000,
                      require_navigation_repair=False, legacy_replay=False, tile_long_pages=None,
                      docx_raster=False):
    if type(docx_raster) is not bool or docx_raster and (
            type(max_bytes) is not int or not 0 < max_bytes <= 200_000_000):
        raise ValueError('mineru_part_manifest_invalid')
    # Passing a path to PdfReader copies the entire input into a BytesIO.
    # The derived image document may be over a gigabyte before splitting.
    stream = (Path(source).open('rb') if docx_raster and isinstance(source, (str, os.PathLike))
              else nullcontext(source))
    with stream as pdf:
        return _prepare_parts(source, output, read_pdf_source(pdf), max_pages, max_bytes,
                              require_navigation_repair, legacy_replay, tile_long_pages, docx_raster)


def _prepare_parts(source, output, inspected, max_pages, max_bytes, require_navigation_repair,
                   legacy_replay, tile_long_pages, docx_raster):
    from pypdf import PdfWriter, Transformation
    from pypdf.generic import DecodedStreamObject, NameObject, RectangleObject
    from .pdf_geometry import source_page_frame
    from .safety import pdf_risk_flags
    from django.conf import settings
    from .pdf_tiles import page_tiles

    reader, risks, repaired, repaired_resources = inspected
    if require_navigation_repair and not repaired:
        raise ValueError('pdf_invalid')
    if risks:
        raise ValueError('pdf_risk_inspection_incomplete' if
                         'pdf_risk_inspection_incomplete' in risks else 'pdf_active_content')
    if not 0 < len(reader.pages) <= getattr(settings, 'MCP_RAG_MAX_PDF_PAGES', 1000):
        raise ValueError('pdf_page_limit')
    if (type(max_pages) is not int or not 1 <= max_pages <= (600 if legacy_replay is True and not docx_raster else 200)
            or type(legacy_replay) is not bool or tile_long_pages is not None and type(tile_long_pages) is not bool):
        raise ValueError('mineru_part_manifest_invalid')
    frames = [source_page_frame(page) for page in reader.pages]
    apply_tiles = not legacy_replay if tile_long_pages is None else tile_long_pages
    plan = page_tiles(frames, max_pages=2000 if docx_raster else 1000) if apply_tiles else [
        {'page':index+1,'top':0,'bottom':frame['height']} for index,frame in enumerate(frames)]
    tiled = len(plan) != len(reader.pages)
    output = Path(output)
    parts = []

    def build(start, count):
        writer = PdfWriter()
        has_annotations = False
        for tile in plan[start:start + count]:
            page = reader.pages[tile['page']-1]
            frame = frames[tile['page']-1]
            if page.get('/UserUnit', 1) != 1:
                raise ValueError('mineru_geometry_unsupported')
            if frame['width'] * frame['height'] > getattr(settings, 'MCP_RAG_MAX_PDF_PIXELS', 20_000_000):
                raise ValueError('pdf_pixel_limit')
            has_annotations |= bool(page.get('/Annots'))
            if tiled and page.get('/Annots'):
                # Never silently relocate an annotation during strip cropping.
                raise ValueError('mineru_geometry_unsupported')
            normalized = writer.add_page(page)
            if tiled and page.get('/Contents') is not None:
                # Repeated source pages share cloned content references in
                # pypdf. Its transformation replaces that shared object, so
                # detach only the content stream before transforming a tile.
                # Resource/image objects remain shared and source bytes stay
                # unchanged; no text extraction or raster substitution occurs.
                content = DecodedStreamObject()
                content.set_data(page.get_contents().get_data())
                normalized[NameObject('/Contents')] = content
            a, b, c, d, e, f = frame['pdf_to_page']
            height = tile['bottom']-tile['top']
            normalized.add_transformation(Transformation((a, -b, c, -d, e, height - f + tile['top'])))
            normalized.rotation = 0
            bounds = RectangleObject((0, 0, frame['width'], height))
            normalized.mediabox = bounds
            normalized.cropbox = RectangleObject(bounds)
            normalized.trimbox = RectangleObject(bounds)
            normalized.bleedbox = RectangleObject(bounds)
            normalized.artbox = RectangleObject(bounds)
        return writer, has_annotations

    start = 0
    while start < len(plan):
        count = min(max_pages, len(plan) - start)
        if docx_raster:
            if len(parts) >= 20:
                raise ValueError('mineru_file_page_limit')
            writer, has_annotations, count = _raster_part(build, start, count, max_bytes)
        else:
            writer, has_annotations = build(start, count)
        target = output / f'part-{len(parts) + 1:04d}.pdf'
        with target.open('xb') as stream:
            writer.write(stream)
        if not 0 < target.stat().st_size <= max_bytes:
            raise ValueError('mineru_file_too_large')
        with target.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if tiled:
            _verify_visible_tiles(source, target, plan[start:start+count], frames=frames)
        elif repaired or repaired_resources or has_annotations:
            _verify_visible_pages(source, target, start, count)
        parts.append({'number': len(parts) + 1, 'page_start': start + 1, 'page_count': count,
                      'sha256': digest, 'size': target.stat().st_size})
        start += count
    return parts


def _verify_visible_tiles(source, derived, tiles, *, frames=None):
    """Compare each transmitted window with the exact original visible pixels."""
    from contextlib import closing
    import math
    import pypdfium2
    import pypdfium2.raw as raw
    from .pdf_geometry import source_page_frame
    if frames is None:
        reader, *_ = read_pdf_source(source)
        frames = [source_page_frame(page) for page in reader.pages]
    flags = (raw.FPDF_ANNOT | raw.FPDF_RENDER_NO_SMOOTHTEXT
             | raw.FPDF_RENDER_NO_SMOOTHIMAGE | raw.FPDF_RENDER_NO_SMOOTHPATH)
    with pypdfium2.PdfDocument(source) as original, pypdfium2.PdfDocument(derived) as normalized:
        for index,tile in enumerate(tiles):
            with closing(original[tile['page']-1]) as left, closing(normalized[index]) as right:
                frame = frames[tile['page']-1]
                a,b,c,d,e,f = frame['page_to_pdf']
                points = [(a*x+c*y+e,b*x+d*y+f) for x in (0,frame['width'])
                          for y in (tile['top'],tile['bottom'])]
                # Crop the source's PDF viewport before rasterization. Bitmap
                # cropping instead scales the full fractional-height page to
                # ceil(height), giving different pixel spacing from the tile.
                left.set_cropbox(min(x for x,y in points),min(y for x,y in points),
                                 max(x for x,y in points),max(y for x,y in points))
                width, height = frame['width'], tile['bottom']-tile['top']
                def render(page):
                    # PDFium subtracts crop endpoints through float32. Use the
                    # same source-bound pixel canvas on both sides so a height
                    # of 1152.000488 does not acquire an extra pixel row. Pixel
                    # bytes must still match exactly; no image tolerance exists.
                    if any(abs(actual-expected) > max(0.001, frame['height']*1e-7)
                           for actual,expected in zip(page.get_size(), (width,height))):
                        raise ValueError('pdf_invalid')
                    w,h = math.ceil(width),math.ceil(height)
                    bitmap = pypdfium2.PdfBitmap.new_native(w,h,raw.FPDFBitmap_BGR)
                    bitmap.fill_rect((255,255,255,255),0,0,w,h)
                    raw.FPDF_RenderPageBitmap(bitmap,page,0,0,w,h,0,flags)
                    return bitmap
                with closing(render(left)) as a, closing(render(right)) as b:
                    x,y = a.to_pil(),b.to_pil()
                    try:
                        if x.size!=y.size or x.tobytes()!=y.tobytes():
                            raise ValueError('pdf_invalid')
                    finally:
                        x.close();y.close()


def _verify_visible_pages(source, derived, start, count):
    """A source repair must leave every rendered physical page unchanged."""
    from contextlib import closing
    import pypdfium2
    with pypdfium2.PdfDocument(source) as original, pypdfium2.PdfDocument(derived) as normalized:
        for index in range(count):
            with closing(original[start + index]) as left, closing(normalized[index]) as right:
                left_size, right_size = left.get_size(), right.get_size()
                size_delta = max(abs(a - b) for a, b in zip(left_size, right_size))
                if size_delta > 0.0001:
                    raise ValueError('pdf_invalid')
                scale = min(1.0, 1200 / max(left_size))
                render_options = [{}]
                # PDFium rounds page bounds and their translated difference
                # separately through float32. Only that sub-0.0001pt size
                # discrepancy permits an exact non-antialiased comparison;
                # there is no pixel-distance or changed-area tolerance.
                if size_delta:
                    render_options.append({'no_smoothtext': True, 'no_smoothimage': True,
                                           'no_smoothpath': True})
                for options in render_options:
                    with closing(left.render(scale=scale, draw_annots=True, **options)) as left_bitmap, \
                            closing(right.render(scale=scale, draw_annots=True, **options)) as right_bitmap:
                        left_image, right_image = left_bitmap.to_pil(), right_bitmap.to_pil()
                        try:
                            same = (left_image.size == right_image.size
                                    and left_image.tobytes() == right_image.tobytes())
                        finally:
                            left_image.close()
                            right_image.close()
                    if same:
                        break
                else:
                    raise ValueError('pdf_invalid')


def main():
    # This entry is run by the existing bounded sandbox, without ORM or secrets.
    sys.stdout.reconfigure(encoding='utf-8', errors='strict')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    request = json.loads(sys.argv[1])
    from django.conf import settings
    settings.configure(**request['settings'])
    from ingestion.pdf_input import prepare_pdf_parts
    parts = prepare_pdf_parts(Path(os.environ['MCP_RAG_SANDBOX_INPUT']),
                              Path(os.environ['MCP_RAG_SANDBOX_OUTPUT']),
                              max_pages=request.get('max_pages', 200),
                              docx_raster=request.get('docx_raster', False),
                              legacy_replay=request.get('legacy_replay', False),
                              tile_long_pages=request.get('tile_long_pages'),
                              require_navigation_repair=request.get('require_navigation_repair', False))
    sys.stdout.write(json.dumps({'schema': 'mineru-parts/v1', 'parts': parts}))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        sys.stdout.write(json.dumps({'error_code': str(error)}))
        raise SystemExit(1)
