import hashlib
import json
import re
import unicodedata

from documents.models import DocumentVersion


KNOWN_SPLITS = ('train', 'validation', 'test')
_SHA256 = re.compile(r'^[0-9a-f]{64}$', re.IGNORECASE)
_MAX_SOURCE_ID = 2**63 - 1
_MAX_TEXT_LENGTH = 1_000_000


def dataset_fingerprint(splits):
    """Return the stable SHA-256 for an import manifest."""
    try:
        payload = json.dumps(
            splits, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
            allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ValueError('Invalid dataset manifest') from exc
    return hashlib.sha256(payload.encode()).hexdigest()


def _normalized(value):
    if not isinstance(value, str):
        return ''
    return ''.join(
        character for character in unicodedata.normalize('NFKC', value).casefold()
        if character.isalnum())


def _reason(code, split=None, index=None):
    result = {'code': code}
    if split is not None:
        result['split'] = split
    if index is not None:
        result['index'] = index
    return result


def audit_training_splits(splits, *, knowledge_base_id=None):
    reasons = []
    if not isinstance(splits, dict):
        return {'valid': False, 'reasons': [_reason('invalid_splits')],
                'row_count': 0, 'splits': [], 'source_version_ids': [],
                'authorization_refs': []}
    if not splits:
        return {'valid': False, 'reasons': [_reason('empty_splits')],
                'row_count': 0, 'splits': [], 'source_version_ids': [],
                'authorization_refs': []}

    # The manifest is persisted and later fingerprinted. Reject values which
    # are not strict JSON (notably NaN/Infinity) before a non-standard snapshot
    # or a late database error can escape the import boundary.
    try:
        json.dumps(splits, ensure_ascii=False, sort_keys=True,
                   separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        reasons.append(_reason('invalid_manifest'))

    split_names = [name for name in KNOWN_SPLITS if name in splits]
    for name in splits:
        if name not in KNOWN_SPLITS:
            reasons.append(_reason('unknown_split', name))

    indexed_rows = []
    for split_name in split_names:
        rows = splits[split_name]
        if not isinstance(rows, (list, tuple)):
            reasons.append(_reason('invalid_split_rows', split_name))
            continue
        if not rows:
            reasons.append(_reason('empty_split', split_name))
            continue
        for index, row in enumerate(rows):
            indexed_rows.append((split_name, index, row))

    version_ids = {
        row.get('document_version_id')
        for _, _, row in indexed_rows
        if isinstance(row, dict) and type(row.get('document_version_id')) is int
        and 0 < row['document_version_id'] <= _MAX_SOURCE_ID
    }
    versions = {
        version.pk: version
        for version in DocumentVersion.objects.select_related(
            'document__knowledge_base').filter(pk__in=version_ids)
    }
    text_owners = {}
    family_owners = {}
    document_owners = {}
    content_owners = {}
    source_version_ids = set()
    authorization_refs = set()

    for split_name, index, row in indexed_rows:
        if not isinstance(row, dict):
            reasons.append(_reason('invalid_row', split_name, index))
            continue
        if row.get('authorized') is not True:
            reasons.append(_reason('unauthorized', split_name, index))

        version_id = row.get('document_version_id')
        family = row.get('document_family')
        project_id = row.get('project_id')
        source_version = row.get('version')
        source_sha256 = row.get('source_sha256')
        text = row.get('text')
        authorization_ref = row.get('authorization_ref')
        well_formed = (
            type(version_id) is int and 0 < version_id <= _MAX_SOURCE_ID
            and isinstance(family, str) and bool(family.strip()) and len(family) <= 256
            and type(project_id) is int and 0 < project_id <= _MAX_SOURCE_ID
            and type(source_version) is int and 0 < source_version <= _MAX_SOURCE_ID
            and isinstance(source_sha256, str) and _SHA256.fullmatch(source_sha256)
            and isinstance(text, str) and bool(text.strip()) and len(text) <= _MAX_TEXT_LENGTH
            and isinstance(authorization_ref, str) and bool(authorization_ref.strip())
            and len(authorization_ref) <= 256
        )
        if not well_formed:
            reasons.append(_reason('invalid_row', split_name, index))
            continue

        version = versions.get(version_id)
        if version is None:
            reasons.append(_reason('unknown_version', split_name, index))
        else:
            source_version_ids.add(version.pk)
            authorization_refs.add(authorization_ref)
            # Labels are user-supplied; immutable source identity is not.
            if document_owners.setdefault(version.document_id, split_name) != split_name:
                reasons.append(_reason('document_cross_split', split_name, index))
            if content_owners.setdefault(version.sha256.lower(), split_name) != split_name:
                reasons.append(_reason('source_content_cross_split', split_name, index))
            if version.status == DocumentVersion.Status.WITHDRAWN:
                reasons.append(_reason('withdrawn_version', split_name, index))
            if (source_version != version.version
                    or source_sha256.lower() != version.sha256.lower()
                    or project_id != version.document.knowledge_base.project_id):
                reasons.append(_reason('source_mismatch', split_name, index))
            # A caller-supplied authorization revision is an immutable sample
            # claim.  If present, it must still be the source library's live
            # policy revision; otherwise a stale snapshot could be published
            # through the adapter gate after access was changed.
            if (row.get('authorization_policy_version') is not None
                    and (type(row.get('authorization_policy_version')) is not int
                         or row.get('authorization_policy_version')
                         != version.document.knowledge_base.policy_version)):
                reasons.append(_reason('authorization_policy_changed', split_name, index))
            if (knowledge_base_id is not None
                    and version.document.knowledge_base_id != knowledge_base_id):
                reasons.append(_reason('scope_mismatch', split_name, index))

        normalized_text = _normalized(text)
        if not normalized_text:
            reasons.append(_reason('invalid_row', split_name, index))
        else:
            previous = text_owners.setdefault(normalized_text, (split_name, index))
            if previous != (split_name, index):
                code = ('duplicate_in_split' if previous[0] == split_name
                        else 'near_duplicate_cross_split')
                reasons.append(_reason(code, split_name, index))

        normalized_family = _normalized(family)
        previous_split = family_owners.setdefault(normalized_family, split_name)
        if previous_split != split_name:
            reasons.append(_reason('family_cross_split', split_name, index))

    return {
        'valid': not reasons,
        'reasons': reasons,
        'row_count': len(indexed_rows),
        'splits': split_names,
        'source_version_ids': sorted(source_version_ids),
        'authorization_refs': sorted(authorization_refs),
    }


def validate_training_examples(examples):
    return audit_training_splits({'train': examples})['valid']


def validate_split_isolation(splits):
    return audit_training_splits(splits)['valid']
