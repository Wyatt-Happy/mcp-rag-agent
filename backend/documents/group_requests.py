"""Shared original-version validation and request helpers for direct group creation."""
import hashlib
import json

from django.db.models import F

from knowledge_bases.models import KnowledgeBase
from .models import Document, DocumentVersion
from .workspace import _known_uploads, _published, visible_file_versions


def _text(value, maximum, *, required=False):
    if (not isinstance(value, str) or len(value) > maximum or '\x00' in value
            or required and not value.strip()):
        raise ValueError('Invalid group request text')
    return value.strip()


def _versions(version_ids, *, allow_empty=False):
    if (not isinstance(version_ids, list) or not (0 if allow_empty else 1) <= len(version_ids) <= 100
            or any(type(value) is not int or not 0 < value < 2**63 for value in version_ids)):
        raise ValueError('A nonempty original version list is required')
    return sorted(set(version_ids))


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def _initial_versions(applicant, version_ids, *, clearance=None):
    references = list(DocumentVersion.objects.filter(pk__in=version_ids).values(
        'pk', 'document_id', 'document__knowledge_base_id'))
    if len(references) != len(version_ids):
        raise PermissionError('Initial original versions unavailable')
    library_ids = {row['document__knowledge_base_id'] for row in references}
    document_ids = {row['document_id'] for row in references}
    # Match the existing KB -> document/version write order. Re-read eligibility
    # after locks; the request's version IDs never silently become latest IDs.
    list(KnowledgeBase.objects.select_for_update().filter(pk__in=library_ids).order_by('pk'))
    list(Document.objects.select_for_update().filter(pk__in=document_ids).order_by('pk'))
    query = _published(_known_uploads(visible_file_versions(applicant))).filter(
        pk__in=version_ids, source_upload__user_id=applicant.pk, document__sharing_allowed=True,
        source_clearance__gte=F('document__knowledge_base__security_level'),
        document__knowledge_base_id__in=library_ids)
    if clearance is not None:
        query = query.filter(document__knowledge_base__security_level__lte=clearance)
    versions = list(query.select_for_update(of=('self',)).select_related('document').order_by('pk'))
    if len(versions) != len(version_ids):
        raise PermissionError('Only current eligible original uploads can initialize a group')
    return versions
