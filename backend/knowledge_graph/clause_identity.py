"""Clause labels are source-scoped identities, never library-wide aliases."""
import hashlib
import json
import re
import unicodedata

from django.db.models import CharField, Count, Exists, F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Cast, Concat

PREFIX = 'clause:v1:'
SCOPED_CLAUSE = r'^clause:v1:[1-9][0-9]*:[0-9a-f]{64}$'
BARE_CLAUSE = r'^\s*(?:第\s*|条款\s*|clause\s*)?[0-9]+(?:\.[0-9]+)+(?:\s*[条节项])?\s*$'


def clause_identifier(version_id, name, section_path):
    if (type(version_id) is not int or version_id < 1 or not isinstance(name, str) or not name.strip()
            or not isinstance(section_path, list) or any(not isinstance(part, str) for part in section_path)):
        raise ValueError('Invalid clause identity source')
    def normalized(value):
        return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())
    payload = json.dumps([normalized(name), [normalized(part) for part in section_path]],
                         ensure_ascii=False, separators=(',', ':'))
    return f'{PREFIX}{version_id}:' + hashlib.sha256(payload.encode()).hexdigest()


def filter_clause_identity(query):
    """Hide ambiguous legacy clauses and mismatched scoped source bindings.

    This is an identity restriction only. The caller still applies its current
    QA/browse authorization and source/provenance checks. History is not edited.
    """
    from .models import Alias, Entity, RelationEvidence
    ambiguous = (Alias.objects.filter(status='confirmed', content_retired_at__isnull=True,
        source_version__isnull=False, entity__entity_type='clause')
        .filter(Q(entity__canonical_name__iregex=BARE_CLAUSE) | Q(name__iregex=BARE_CLAUSE))
        .exclude(entity__canonical_identifier__startswith=PREFIX).order_by()
        .values('entity_id').annotate(source_count=Count('source_version_id', distinct=True))
        .filter(source_count__gt=1).values('entity_id'))
    if query.model is Entity:
        named = Alias.objects.filter(entity_id=OuterRef('pk'), status='confirmed',
            content_retired_at__isnull=True, source_version__status='searchable',
            source_version__deletion_request__isnull=True).filter(
                entity__canonical_identifier__startswith=Concat(Value(PREFIX),
                    Cast(F('source_version_id'), CharField()), Value(':'))).exclude(locator={})
        return query.exclude(pk__in=Subquery(ambiguous)).filter(
            ~Q(entity_type='clause') | ~Q(canonical_identifier__startswith=PREFIX)
            | (Q(canonical_identifier__regex=SCOPED_CLAUSE) & Q(Exists(named))))
    fields = ('entity',) if query.model is Alias else ('subject', 'object') if query.model is RelationEvidence else ()
    expected = Concat(Value(PREFIX), Cast(F('source_version_id'), CharField()), Value(':'))
    for field in fields:
        query = query.exclude(**{field + '_id__in': Subquery(ambiguous)})
        legacy = ~Q(**{field + '__canonical_identifier__startswith': PREFIX})
        if query.model is RelationEvidence:
            # A legacy node's name in some other file cannot validate this edge.
            named_in_source = Alias.objects.filter(entity_id=OuterRef(field + '_id'),
                source_version_id=OuterRef('source_version_id'), content_retired_at__isnull=True,
                status='confirmed').exclude(locator={})
            legacy &= Q(Exists(named_in_source))
        query = query.filter(~Q(**{field + '__entity_type': 'clause'})
            | legacy
            | (Q(**{field + '__canonical_identifier__regex': SCOPED_CLAUSE})
               & Q(**{field + '__canonical_identifier__startswith': expected})))
    return query


def same_clause_scope(left, right):
    if left.entity_type != 'clause' and right.entity_type != 'clause':
        return True
    return (left.entity_type == right.entity_type == 'clause'
            and re.fullmatch(SCOPED_CLAUSE, left.canonical_identifier) is not None
            and left.canonical_identifier == right.canonical_identifier)
