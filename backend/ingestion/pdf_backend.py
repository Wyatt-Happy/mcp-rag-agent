"""Validate retained PDF preview evidence; native extraction is retired."""
import math

from .pdf_geometry import CROP_RENDER_VERSION, CROP_COORDINATE_SPACE, validate_page_frame

PDF_IMAGE_REGIONS_VERSION = 'pdf-embedded-image-regions/v2'
MAX_PDF_IMAGE_REGIONS_PER_PAGE = 1000
MAX_PDF_IMAGE_REGIONS_PER_DOCUMENT = 5000


def validate_pdf_image_regions(record, version_id, pixel_limit):
    """Validate the untrusted child's region schema and source geometry."""
    schema = record.get('image_regions_version')
    if schema is None:
        if record.get('source_frame_version') == 'pdf-visible-frame/v1':
            if (record.get('coordinate_space') != CROP_COORDINATE_SPACE
                    or record.get('render_version') != CROP_RENDER_VERSION):
                raise ValueError('parser_product_invalid')
            for page in record['pages']:
                frame = validate_page_frame(page.get('frame'))
                if (page.get('width') != frame['width'] or page.get('height') != frame['height']
                        or page.get('rotation') != frame['rotation']
                        or page.get('coordinate_origin') != [0, 0] or 'image_regions' in page
                        or frame['width'] * frame['height'] > pixel_limit):
                    raise ValueError('parser_product_invalid')
            return
        if ('image-regions-' in record.get('parser_version', '')
                or record.get('coordinate_space') is not None
                or record.get('render_version') == CROP_RENDER_VERSION
                or any('image_regions' in page or 'frame' in page for page in record['pages'])):
            raise ValueError('parser_product_invalid')
        return  # Older artifacts remain readable; they do not gain regions.
    if schema not in {'pdf-embedded-image-regions/v1', PDF_IMAGE_REGIONS_VERSION}:
        raise ValueError('parser_product_invalid')
    if schema == PDF_IMAGE_REGIONS_VERSION:
        if (record.get('coordinate_space') != CROP_COORDINATE_SPACE
                or record.get('render_version') != CROP_RENDER_VERSION
                or '-coords-v5-' not in record.get('parser_version', '')):
            raise ValueError('parser_product_invalid')
    elif (record.get('coordinate_space') is not None or record.get('render_version') == CROP_RENDER_VERSION
          or any('frame' in page for page in record['pages'])):
        raise ValueError('parser_product_invalid')
    total = 0
    fields = {'figure_id', 'version_id', 'page', 'bbox', 'source_bbox',
              'source_size', 'source_spans', 'content_kind', 'quality_status'}
    for page in record['pages']:
        if schema == PDF_IMAGE_REGIONS_VERSION:
            try:
                frame = validate_page_frame(page.get('frame'))
            except (ValueError, TypeError, KeyError):
                raise ValueError('parser_product_invalid') from None
            if (page.get('width') != frame['width'] or page.get('height') != frame['height']
                    or page.get('coordinate_origin') != frame['parser_box'][:2]
                    or page.get('rotation') != frame['rotation']):
                raise ValueError('parser_product_invalid')
        regions = page.get('image_regions')
        origin = page.get('coordinate_origin')
        if (not isinstance(regions, list) or len(regions) > MAX_PDF_IMAGE_REGIONS_PER_PAGE
                or not isinstance(origin, list) or len(origin) != 2
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in origin)
                or any(type(page.get(key)) not in (int, float) or not math.isfinite(page[key])
                       or page[key] <= 0 for key in ('width', 'height'))
                or page['width'] * page['height'] > pixel_limit
                or not isinstance(page.get('routes'), list)):
            raise ValueError('parser_product_invalid')
        total += len(regions)
        if total > MAX_PDF_IMAGE_REGIONS_PER_DOCUMENT:
            raise ValueError('parser_product_invalid')
        if regions and not set(page['routes']) & {'visual_review', 'ocr_pending'}:
            raise ValueError('parser_product_invalid')
        for ordinal, region in enumerate(regions, 1):
            if (not isinstance(region, dict) or set(region) != fields
                    or region['figure_id'] != f"{version_id}:pdf:p{page['page']}:image:{ordinal}"
                    or type(region['version_id']) is not int or region['version_id'] != version_id
                    or type(region['page']) is not int or region['page'] != page['page']
                    or region['content_kind'] != 'embedded_image' or region['quality_status'] != 'unreviewed'):
                raise ValueError('parser_product_invalid')
            source_size, source_bbox = region['source_size'], region['source_bbox']
            box = region['bbox']
            if (not isinstance(source_size, list) or len(source_size) != 2
                    or any(type(value) is not int or value <= 0 for value in source_size)
                    or source_size[0] * source_size[1] > pixel_limit
                    or not isinstance(source_bbox, list) or len(source_bbox) != 4
                    or any(type(value) not in (int, float) or not math.isfinite(value) for value in source_bbox)
                    or source_bbox[0] >= source_bbox[2] or source_bbox[1] >= source_bbox[3]
                    or not isinstance(box, list) or len(box) != 4
                    or any(type(value) not in (int, float) or not math.isfinite(value)
                           or not 0 <= value <= 1 for value in box)
                    or box[0] >= box[2] or box[1] >= box[3]
                    or box != _bbox(source_bbox, page['width'], page['height'], origin)
                    or region['source_spans'] != [{'page': page['page'], 'bbox': box}]
                    or type(region['source_spans'][0]['page']) is not int
                    or any(type(value) not in (int, float)
                           for value in region['source_spans'][0]['bbox'])):
                raise ValueError('parser_product_invalid')


def _bbox(box, width, height, origin=(0, 0)):
    if (not box or len(box) != 4 or width <= 0 or height <= 0
            or not all(isinstance(value, (int, float)) and math.isfinite(value)
                       for value in box)):
        raise ValueError('pdf_invalid_bbox')
    x0, top, x1, bottom = box
    if x1 < x0 or bottom < top:
        raise ValueError('pdf_invalid_bbox')
    values = [(x0 - origin[0]) / width, (top - origin[1]) / height,
              (x1 - origin[0]) / width, (bottom - origin[1]) / height]
    return [round(max(0.0, min(1.0, value)), 6) for value in values]
