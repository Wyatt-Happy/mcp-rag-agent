"""Versioned visible PDF frames shared by parsing and isolated rendering."""
import math

CROP_RENDER_VERSION = 'pypdfium2-visible-cropbox-v1'
MEDIA_RENDER_VERSION = 'pypdfium2-media-box-v1'
CROP_COORDINATE_SPACE = 'rotated_cropbox/v1'


def page_frame(media, crop, rotation):
    for bounds in (media, crop):
        if (not isinstance(bounds, (list, tuple)) or len(bounds) != 4
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in bounds)
                or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]):
            raise ValueError('pdf_invalid_page_frame')
    if type(rotation) is not int or rotation not in (0, 90, 180, 270):
        raise ValueError('pdf_invalid_page_frame')
    mx0, my0, mx1, my1 = media
    visible = [max(media[0], crop[0]), max(media[1], crop[1]),
               min(media[2], crop[2]), min(media[3], crop[3])]
    if visible[0] >= visible[2] or visible[1] >= visible[3]:
        raise ValueError('pdf_invalid_page_frame')
    matrix = {0: [1, 0, 0, -1, -mx0, my1],
              90: [0, 1, 1, 0, -my0, -mx0],
              180: [-1, 0, 0, 1, mx1, -my0],
              270: [0, -1, -1, 0, my1, mx1]}[rotation]
    a, b, c, d, e, f = matrix
    points = [(a*x+c*y+e, b*x+d*y+f)
              for x in (visible[0], visible[2]) for y in (visible[1], visible[3])]
    left, top = min(point[0] for point in points), min(point[1] for point in points)
    width = max(point[0] for point in points) - left
    height = max(point[1] for point in points) - top
    matrix[4] -= left
    matrix[5] -= top
    e, f = matrix[4:]
    determinant = a*d-b*c
    inverse = [d/determinant, -b/determinant, -c/determinant, a/determinant,
               (c*f-d*e)/determinant, (b*e-a*f)/determinant]
    # pdfplumber adds its normalized MediaBox origin to pdfminer's local CTM.
    origin = [mx0, -my0] if rotation in (0, 180) else [my0, -mx0]
    parser_box = [origin[0]+left, origin[1]+top,
                  origin[0]+left+width, origin[1]+top+height]
    return {'media_box_pdf': list(media), 'crop_box_pdf': list(crop),
            'visible_box_pdf': visible, 'rotation': rotation, 'width': width, 'height': height,
            'pdf_to_page': matrix, 'page_to_pdf': inverse, 'parser_box': parser_box}


def source_page_frame(page):
    rotation = page.get('/Rotate', 0)
    if isinstance(rotation, bool) or not isinstance(rotation, int) or rotation % 90:
        raise ValueError('pdf_invalid_page_frame')
    media = page.get('/MediaBox')
    crop = page.get('/CropBox', media)
    for bounds in (media, crop):
        if (not isinstance(bounds, (list, tuple)) or len(bounds) != 4
                or any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in bounds)):
            raise ValueError('pdf_invalid_page_frame')
    return page_frame([float(value) for value in media],
                      [float(value) for value in crop], int(rotation) % 360)


def validate_page_frame(frame):
    if not isinstance(frame, dict):
        raise ValueError('pdf_invalid_page_frame')
    expected = page_frame(frame.get('media_box_pdf'), frame.get('crop_box_pdf'), frame.get('rotation'))
    if set(frame) != set(expected):
        raise ValueError('pdf_invalid_page_frame')
    for key, value in expected.items():
        actual = frame[key]
        actual_values = actual if isinstance(actual, list) else [actual]
        expected_values = value if isinstance(value, list) else [value]
        if (len(actual_values) != len(expected_values)
                or any(type(item) not in (int, float) or not math.isfinite(item) for item in actual_values)
                or actual_values != expected_values):
            raise ValueError('pdf_invalid_page_frame')
    return expected
