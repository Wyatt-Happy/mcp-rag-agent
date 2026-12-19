"""Persisted, credential-bound model snapshots; no transport or process cache."""
import hashlib
import hmac
import json
import os

from django.conf import settings
from django.db import transaction

from .models import ModelAvailability, ModelBinding, ModelConfiguration


SNAPSHOT_FIELDS = {'dependency_digest', 'availability_revision', 'selection_mode'}
EMBEDDING_WRITE_PURPOSE = 'embedding_write'


class ModelConfigurationChanged(ValueError):
    pass


def _public(configuration):
    return {key: value for key, value in configuration.items() if key != 'secret_ref' and key not in SNAPSHOT_FIELDS}


def _credential(configuration):
    from .configuration import saved_api_key
    secret = configuration.get('secret_ref', '')
    if secret:
        return settings.MCP_RAG_MODEL_TOKEN if secret == 'MCP_RAG_MODEL_TOKEN' else os.environ.get(secret, '')
    if configuration.get('profile_id'):
        return saved_api_key(configuration['profile_id'], configuration['endpoint'])
    return ''


def _digest(configuration, purpose):
    values = {**_public(configuration), 'dependency_purpose': purpose,
              'credential': _credential(configuration)}
    return hmac.new(settings.SECRET_KEY.encode(), b'mcp-rag/model-dependency/v1\0'
        + json.dumps(values, sort_keys=True, ensure_ascii=True,
            separators=(',', ':'), allow_nan=False).encode(), hashlib.sha256).hexdigest()


def _profile_digest(profile):
    return _digest({**profile.configuration, 'profile_id': profile.pk, 'binding_revision': 0}, profile.purpose)


def configuration_snapshot(purpose='chat'):
    from .configuration import current_configuration
    raw = current_configuration(purpose)
    if raw.get('disabled'):
        return dict(raw)
    availability = ModelAvailability.objects.filter(profile_id=raw.get('profile_id')).first()
    return {**_public(raw), 'dependency_digest': _digest(raw, purpose),
            'availability_revision': availability.revision if availability else 0, 'selection_mode': 'binding'}


def _embedding_write_configuration(binding):
    from .configuration import _is_embedding_write_profile
    if (binding is None or not binding.profile_id or binding.revision < 1
            or not _is_embedding_write_profile(binding.profile)):
        raise ModelConfigurationChanged('embedding_write_unavailable')
    return {**binding.profile.configuration, 'profile_id': binding.profile_id,
            'binding_revision': binding.revision}


def embedding_write_snapshot():
    """Resolve the server-managed writer without changing the default read binding."""
    binding = ModelBinding.objects.select_related('profile').filter(purpose=EMBEDDING_WRITE_PURPOSE).first()
    if binding is None:
        return configuration_snapshot('embedding')
    raw = _embedding_write_configuration(binding)
    availability = ModelAvailability.objects.filter(profile_id=binding.profile_id).first()
    snapshot = {**_public(raw), 'dependency_digest': _digest(raw, EMBEDDING_WRITE_PURPOSE),
                'availability_revision': availability.revision if availability else 0,
                'selection_mode': EMBEDDING_WRITE_PURPOSE}
    if not snapshot_is_current(snapshot, 'embedding'):
        raise ModelConfigurationChanged('embedding_write_unavailable')
    return snapshot


def effective_embedding():
    """Summarize the verified index writer without exposing an editable profile or probing the model."""
    try:
        snapshot = embedding_write_snapshot()
        if snapshot.get('disabled'):
            return {'status': 'unconfigured', 'managed': False, 'label': None}
        managed = snapshot.get('selection_mode') == EMBEDDING_WRITE_PURPOSE
        # The managed writer has already passed this check in embedding_write_snapshot.
        if managed or snapshot_is_current(snapshot, 'embedding'):
            return {'status': 'configured', 'managed': managed, 'label': snapshot['label']}
    except (ValueError, TypeError, KeyError, ModelConfiguration.DoesNotExist):
        # A broken managed writer must not advertise the ordinary binding as a fallback.
        managed = ModelBinding.objects.filter(purpose=EMBEDDING_WRITE_PURPOSE).exists()
    return {'status': 'unavailable', 'managed': managed, 'label': None}


def snapshot_is_current(snapshot, purpose, *, lock=False):
    from .configuration import ACTIVE_PURPOSES, current_configuration
    if not isinstance(snapshot, dict) or purpose not in ACTIVE_PURPOSES:
        return False
    if lock and not transaction.get_connection().in_atomic_block:
        raise ValueError('Dependency locks require a transaction')
    if snapshot.get('disabled'):
        current = current_configuration(purpose)
        return current.get('disabled') is True and snapshot == current
    if (set(snapshot) & SNAPSHOT_FIELDS != SNAPSHOT_FIELDS
            or snapshot.get('selection_mode') not in {'binding', 'explicit', EMBEDDING_WRITE_PURPOSE}
            or type(snapshot.get('availability_revision')) is not int
            or not isinstance(snapshot.get('dependency_digest'), str)):
        return False
    selection = snapshot['selection_mode']
    digest_purpose = purpose
    try:
        bindings = ModelBinding.objects
        if lock:
            bindings = bindings.select_for_update()
        if selection == EMBEDDING_WRITE_PURPOSE:
            if (purpose != 'embedding' or type(snapshot.get('profile_id')) is not int
                    or type(snapshot.get('binding_revision')) is not int
                    or snapshot['availability_revision'] < 1):
                return False
            expected = _embedding_write_configuration(bindings.filter(purpose=EMBEDDING_WRITE_PURPOSE).first())
            digest_purpose = EMBEDDING_WRITE_PURPOSE
        elif selection == 'binding':
            # Lock the mutable source before comparing; profile and encrypted
            # credential are immutable, configuration revisions are not.
            bindings.filter(purpose=purpose).first()
            expected = current_configuration(purpose)
            if expected.get('disabled'):
                return False
        else:
            if purpose != 'chat' or type(snapshot.get('profile_id')) is not int:
                return False
            profile = ModelConfiguration.objects.get(pk=snapshot['profile_id'], purpose='chat')
            expected = {**profile.configuration, 'profile_id': profile.pk, 'binding_revision': 0}
        if _public(expected) != _public(snapshot):
            return False
        availability_rows = ModelAvailability.objects
        if lock:
            availability_rows = availability_rows.select_for_update()
        availability = availability_rows.filter(profile_id=expected.get('profile_id')).first()
        if selection != 'binding' or snapshot['availability_revision'] > 0:
            if (availability is None or not availability.is_open
                    or availability.revision != snapshot['availability_revision']
                    or not hmac.compare_digest(availability.verified_digest, _profile_digest(availability.profile))):
                return False
        elif availability is not None and availability.revision > 0:
            return False
        return hmac.compare_digest(snapshot['dependency_digest'], _digest(expected, digest_purpose))
    except (ModelConfiguration.DoesNotExist, ValueError, TypeError, KeyError):
        return False


def assert_configuration_current(snapshot, purpose, *, lock=False):
    if not snapshot_is_current(snapshot, purpose, lock=lock):
        raise ModelConfigurationChanged('model_changed')
    return snapshot


def select_chat_configuration(choice=None):
    from .configuration import current_configuration
    if choice is None:
        raw = current_configuration('chat')
        availability = ModelAvailability.objects.filter(profile_id=raw.get('profile_id'), is_open=True).first()
        if availability is None:
            raise ModelConfigurationChanged('model_unavailable')
        choice = {'profile_id': availability.profile_id, 'revision': availability.revision}
    if (type(choice) is not dict or set(choice) != {'profile_id', 'revision'}
            or any(type(value) is not int or not 0 < value < 2**63 for value in choice.values())):
        raise ValueError('Invalid model choice')
    profile = ModelConfiguration.objects.filter(pk=choice['profile_id'], purpose='chat').first()
    if profile is None:
        raise ModelConfigurationChanged('model_unavailable')
    raw = {**profile.configuration, 'profile_id': profile.pk, 'binding_revision': 0}
    snapshot = {**_public(raw), 'dependency_digest': _digest(raw, 'chat'),
                'availability_revision': choice['revision'], 'selection_mode': 'explicit'}
    assert_configuration_current(snapshot, 'chat')
    return snapshot
