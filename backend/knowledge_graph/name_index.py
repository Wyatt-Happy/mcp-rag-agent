"""Shortlist names during publishing and when expanding a query. Recheck every hit."""
import hashlib

from django.db import models
from django.db.models import Value
from django.db.models.functions import Lower, Replace, Substr

from .frequency import normalize


def name_key(normalized):
    return hashlib.sha256(normalized.encode()).hexdigest() if normalized else None


class _Names(models.QuerySet):
    def update(self, **kwargs):
        field = self.model.name_field
        if field in kwargs:
            value = kwargs[field]
            # An expression (including bulk_update) is resolved inside the DB.
            # Fall back to exact comparison until the next explicit save.
            kwargs['lookup_digest'] = name_key(normalize(value)) if isinstance(value, str) else None
        if kwargs.get('content_retired_at') is not None:
            kwargs['lookup_digest'] = None
        return super().update(**kwargs)

    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        for row in objs:
            row.prepare_name()
        update = kwargs.get('update_fields')
        if update and self.model.name_field in update and 'lookup_digest' not in update:
            kwargs['update_fields'] = [*update, 'lookup_digest']
        return super().bulk_create(objs, *args, **kwargs)


class IndexedName(models.Model):
    """Old writers can still insert NULL. A digest never proves identity."""
    objects = _Names.as_manager()
    lookup_digest = models.CharField(max_length=64, null=True, editable=False)

    class Meta:
        abstract = True

    def prepare_name(self):
        self.lookup_digest = None if self.content_retired_at else name_key(normalize(getattr(self, self.name_field)))

    def save(self, *args, **kwargs):
        fields = kwargs.get('update_fields')
        if fields is None or self.name_field in fields or 'content_retired_at' in fields:
            self.prepare_name()
            if fields is not None:
                kwargs['update_fields'] = {*fields, 'lookup_digest'}
        return super().save(*args, **kwargs)


def compact_name(field):
    compact = Lower(field)
    for space in (' ', '\t', '\n', '\r', '\u3000', '\xa0'):
        compact = Replace(compact, Value(space), Value(''))
    return compact


def lookup_prefix(field):
    # Index exactly the same SQL expression used to shortlist matches at query time.
    return Substr(compact_name(field), 1, 3)


def search_prefixes(text):
    # Include one- and two-character aliases. Very long input falls back to
    # the exact SQL match to bound both the parameter count and planner work.
    if len(text) > 256:
        return ()
    return sorted({text[i:i + size] for i in range(len(text)) for size in (1, 2, 3)})
