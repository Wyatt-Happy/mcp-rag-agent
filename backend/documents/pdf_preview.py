"""Bounded PDF rasterization of a checksum-verified immutable source."""
import hashlib
import json
import math
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore
from django.conf import settings

import pypdfium2
from pypdf import PdfReader

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingestion.pdf_geometry import CROP_RENDER_VERSION, MEDIA_RENDER_VERSION, source_page_frame, validate_page_frame

RENDER_SLOTS = BoundedSemaphore(2)


def render_pdf_page(version, page_number, *, render_version=MEDIA_RENDER_VERSION, frame=None, max_edge=1200):
    if type(max_edge) is not int or max_edge not in {320, 1200}:
        raise ValueError('Unknown page size')
    from .storage import object_path
    maximum = min(settings.MCP_RAG_MAX_UPLOAD_BYTES, 200_000_000)
    with object_path(version.object_key).open('rb') as source:
        data = source.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError('Preview source exceeds local rendering limit')
    if hashlib.sha256(data).hexdigest() != version.sha256:
        raise ValueError('Source integrity failure')
    if not RENDER_SLOTS.acquire(blocking=False):
        raise ValueError('Page renderer busy')
    try:
        try:
            result = subprocess.run(
                [sys.executable, '-I', str(Path(__file__).resolve()), str(page_number),
                 render_version, json.dumps(frame, allow_nan=False), str(max_edge), str(maximum)],
                input=data, capture_output=True, timeout=15, check=False)
        except (subprocess.TimeoutExpired, OSError) as error:
            raise ValueError('Page rendering unavailable') from error
        if result.returncode or not result.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('Page rendering unavailable')
        return result.stdout
    finally:
        RENDER_SLOTS.release()


def _render_snapshot(data, page_number, *, render_version=MEDIA_RENDER_VERSION, frame=None, max_edge=1200):
    if type(max_edge) is not int or max_edge not in {320, 1200}:
        raise ValueError('Unknown page size')
    if render_version not in {MEDIA_RENDER_VERSION, CROP_RENDER_VERSION}:
        raise ValueError('Unknown page renderer')
    if render_version == CROP_RENDER_VERSION:
        validate_page_frame(frame)
        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted and not reader.decrypt(''):
            raise ValueError('Encrypted source unavailable')
        if not 1 <= page_number <= len(reader.pages):
            raise ValueError('Page not found')
        if source_page_frame(reader.pages[page_number - 1]) != frame:
            raise ValueError('Page frame changed')
    with pypdfium2.PdfDocument(data) as pdf:
        if not 1 <= page_number <= len(pdf):
            raise ValueError('Page not found')
        page = pdf[page_number - 1]
        try:
            # Render the complete MediaBox; padding a CropBox bitmap loses
            # evidence outside the crop even when the parser retained it.
            if render_version == CROP_RENDER_VERSION:
                page.set_mediabox(*frame['media_box_pdf'])
                page.set_cropbox(*frame['visible_box_pdf'])
            else:
                page.set_cropbox(*page.get_mediabox())
            dimensions = page.get_size()
            if not all(math.isfinite(value) and 0 < value <= 14400 for value in dimensions):
                raise ValueError('Unsupported page dimensions')
            resolution = min(96 / 72, max_edge / max(dimensions))
            bitmap = page.render(scale=resolution)
            try:
                image = bitmap.to_pil()
                output = BytesIO()
                try:
                    image.save(output, format='PNG')
                finally:
                    image.close()
                return output.getvalue()
            finally:
                bitmap.close()
        finally:
            page.close()


if __name__ == '__main__':
    try:
        maximum = int(sys.argv[5]) if len(sys.argv) > 5 else 64 * 1024 * 1024
        if not 0 < maximum <= 200_000_000:
            raise ValueError('Preview source limit invalid')
        data = sys.stdin.buffer.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError('Preview source too large')
        sys.stdout.buffer.write(_render_snapshot(data, int(sys.argv[1]),
            render_version=sys.argv[2] if len(sys.argv) > 2 else MEDIA_RENDER_VERSION,
            frame=json.loads(sys.argv[3]) if len(sys.argv) > 3 else None,
            max_edge=int(sys.argv[4]) if len(sys.argv) > 4 else 1200))
    except Exception:
        # Native-worker failures expose no PDF content or local paths.
        raise SystemExit(1)
