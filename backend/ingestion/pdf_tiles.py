"""Bounded geometric page windows for long scan strips; never extracts text."""
from copy import deepcopy
from dataclasses import replace
import math

from .mineru_local_result import LOCAL_PARSER_VERSION


def page_tiles(pages, *, max_pages=1000):
    if (type(max_pages) is not int or not 1 <= max_pages <= 2000
            or not isinstance(pages, list) or not 1 <= len(pages) <= max_pages):
        raise ValueError('mineru_part_manifest_invalid')
    result = []
    for number, page in enumerate(pages, 1):
        width, height = page.get('width'), page.get('height')
        if (type(width) not in (int, float) or type(height) not in (int, float)
                or not all(math.isfinite(v) and v > 0 for v in (width, height))):
            raise ValueError('mineru_geometry_unsupported')
        top = 0
        window = max(64, math.floor(width * 1.6)) if height > width * 3 else height
        while top < height:
            bottom = min(height, top + window)
            result.append({'page':number, 'top':top, 'bottom':bottom})
            if len(result) > max_pages:
                raise ValueError('mineru_file_page_limit')
            if bottom == height:
                break
            top = bottom - 32  # Preserve complete text lines at window boundaries.
    return result


def virtual_record(record, tiles):
    result = deepcopy(record)
    result['pages'] = []
    for index, tile in enumerate(tiles, 1):
        source = record['pages'][tile['page'] - 1]
        result['pages'].append({**source, 'page':index, 'page_label':str(index),
            'height':tile['bottom']-tile['top'], 'rotation':0,
            'routes':['ocr_pending'], 'quality_flags':[]})
    result['page_count'] = len(tiles)
    return result


def remap_tiles(chunks, flags, parsed, original, tiles):
    """Map already-adapted provider blocks back to immutable original page boxes."""
    def location(value):
        result = deepcopy(value)
        number = result.get('page')
        if type(number) is not int or not 1 <= number <= len(tiles):
            raise ValueError('mineru_source_location_invalid')
        tile = tiles[number-1]
        source = original['pages'][tile['page']-1]
        result.update(page=tile['page'], page_label=source.get('page_label'))
        if 'bbox' in result:
            box = result['bbox']
            if (not isinstance(box, (list,tuple)) or len(box)!=4
                    or any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=1 for v in box)
                    or box[0]>=box[2] or box[1]>=box[3]):
                raise ValueError('mineru_source_location_invalid')
            result['bbox'] = [box[0], (tile['top']+box[1]*(tile['bottom']-tile['top']))/source['height'],
                              box[2], (tile['top']+box[3]*(tile['bottom']-tile['top']))/source['height']]
        if 'source_spans' in result:
            result['source_spans'] = [location(span) for span in result['source_spans']]
        return result
    mapped = []
    for chunk in chunks:
        locator = location(chunk.locator)
        block = chunk.locator['source_block_id']
        prefix = f"{chunk.version_id}:mineru:p{chunk.locator['page']}:"
        if not block.startswith(prefix):
            raise ValueError('mineru_source_location_invalid')
        physical = f"{chunk.version_id}:mineru:p{locator['page']}:" + block[len(prefix):]
        def identifier(value):
            if value is None:
                return None
            if value != block and not value.startswith(block + ':'):
                raise ValueError('mineru_source_location_invalid')
            return physical + value[len(block):]
        locator['source_block_id'] = physical
        if 'table_id' in locator:
            locator['table_id'] = identifier(locator['table_id'])
        table = deepcopy(chunk.table_data)
        if table is not None and 'table_id' in table:
            table['table_id'] = identifier(table['table_id'])
        mapped.append(replace(chunk, chunk_id=identifier(chunk.chunk_id),
            parent_id=identifier(chunk.parent_id), table_id=identifier(chunk.table_id),
            table_data=table, locator=locator,
            source_spans=[location(span) for span in chunk.source_spans]))
    final = deepcopy(original)
    final.update({key:value for key,value in parsed.items() if key not in {
        'pages','page_count','render_version','coordinate_space','source_frame_version','incomplete_pages'}})
    failed = set()
    counts = {number:sum(tile['page']==number for tile in tiles) for number in range(1,len(original['pages'])+1)}
    for page in final['pages']:
        parts = [parsed['pages'][index] for index,tile in enumerate(tiles) if tile['page']==page['page']]
        # A provider's blank claim is insufficient for a window of a long scan.
        if any('failed' in part['routes'] or counts[page['page']]>1 and 'blank' in part['routes'] for part in parts):
            failed.add(page['page'])
        page['source_routes'] = list(page['routes'])
        page['source_quality_flags'] = list(page['quality_flags'])
        page['quality_flags'] = sorted({flag for part in parts for flag in part['quality_flags']})
        page['routes'] = (['failed'] if page['page'] in failed else
                          ['ocr', 'table'] if any('table' in part['routes'] for part in parts) else
                          ['ocr'] if any('ocr' in part['routes'] for part in parts) else ['blank'])
        if page['page'] in failed:
            page['quality_flags'] = sorted(set(page['quality_flags'])|{'mineru_page_coverage_incomplete'})
    final.update(page_count=len(original['pages']), incomplete_pages=sorted(failed),
        submitted_page_count=len(tiles), source_page_tiles=tiles,
        parser_version=(f'{LOCAL_PARSER_VERSION}-tiles' if parsed['parser_version'] == LOCAL_PARSER_VERSION
                        else 'mineru-cloud-pai-markdown-chunks-v5-tiles'))
    if failed:
        flags = sorted(set(flags)|{'mineru_page_coverage_incomplete'})
    return mapped, flags, final
