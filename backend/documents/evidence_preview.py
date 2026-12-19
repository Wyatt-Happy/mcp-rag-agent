"""Bind PDF evidence to its originating artifact, never to the newest parse."""
from django.db.models import F

from ingestion.models import ContentChunk
from ingestion.publication import publishable_artifacts


def _pdf_sources():
    return ContentChunk.objects.filter(is_current=True,
        version__status='searchable', version__deletion_request__isnull=True,
        parse_artifact__task__version_id=F('version_id'), parse_artifact__task__parser='pdf',
        parse_artifact__in=publishable_artifacts(), parse_artifact__source_sha256=F('version__sha256'),
        parse_artifact__parser_version=F('parser_version'),
        parse_artifact__quality_status__in=['ready', 'approved'])


def _binding(current):
    return {'artifact_id': current.parse_artifact_id, 'generation': current.parse_artifact.task.generation,
            'source_sha256': current.version.sha256, 'knowledge_base_id': current.version.document.knowledge_base_id}


def preview_locator(chunk):
    locator = dict(chunk.locator)
    if not chunk.version.document.name.lower().endswith('.pdf'):
        return locator
    locator['preview_binding'] = None
    current = _pdf_sources().select_related('parse_artifact__task', 'version__document').only(
        'locator', 'source_spans', 'parse_artifact__task__generation', 'version__sha256',
        'version__document__knowledge_base_id').filter(
        pk=chunk.pk, version_id=chunk.version_id, parse_artifact_id=chunk.parse_artifact_id,
        parser_version=chunk.parser_version).first()
    if (current is None or current.locator != chunk.locator or current.source_spans != chunk.source_spans
            or current.version.sha256 != chunk.version.sha256):
        return locator
    locator['preview_binding'] = _binding(current)
    return locator


def graph_preview_locator(version, locator):
    if not version.document.name.lower().endswith('.pdf'):
        return dict(locator)
    return graph_preview_locators([(version, locator)])[0]


def _origin_id(locator):
    reference = locator.get('chunk_id')
    artifact_id = locator.get('parse_artifact_id')
    if (not isinstance(reference, str) or not reference.startswith('evidence:')
            or not reference[9:].isascii() or not reference[9:].isdigit()
            or len(reference[9:]) > 18 or type(artifact_id) is not int):
        return None
    return int(reference[9:])


def graph_preview_locators(pairs):
    """Project a page of authorized graph evidence from one consistent metadata read."""
    result, requests = [], {}
    for version, locator in pairs:
        if not version.document.name.lower().endswith('.pdf'):
            result.append(graph_preview_locator(version, locator))
            continue
        item = {**locator, 'preview_binding': None}
        result.append(item)
        if pk := _origin_id(locator):
            requests.setdefault(pk, []).append((version, item))
    ids = list(requests)
    sources = _pdf_sources().select_related('parse_artifact__task', 'version__document').only(
        'locator', 'parse_artifact__task__generation', 'version__sha256', 'version__document__knowledge_base_id')
    for start in range(0, len(ids), 500):
        for chunk in sources.filter(pk__in=ids[start:start + 500]):
            for version, item in requests[chunk.pk]:
                if (chunk.version_id == version.pk and chunk.version.sha256 == version.sha256
                        and chunk.version.document_id == version.document_id
                        and chunk.version.document.knowledge_base_id == version.document.knowledge_base_id
                        and chunk.parse_artifact_id == item['parse_artifact_id']
                        and all(key in item and item[key] == value for key, value in chunk.locator.items())):
                    item['preview_binding'] = _binding(chunk)
    return result
