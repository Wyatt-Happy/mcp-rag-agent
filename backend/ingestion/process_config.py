"""冻结解析任务所使用的处理配置。

The WeKnora reference resolves a knowledge-base default together with a
per-upload override before a task is queued.  This module keeps that boundary
small and explicit for the Django ingestion pipeline.  The returned mapping is
safe to persist: it contains no credentials, URLs, or other secret material.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping


PROCESS_CONFIG_SCHEMA_VERSION = 'ingestion-process-config/v1'

# These are deliberately ordinary JSON values.  A missing key means "use this
# default"; an explicitly supplied false or zero is handled by validation and
# is never treated as if it were missing.
DEFAULT_PROCESS_CONFIG = {
    'native_parser': True,
    'parser_engine': 'routing',
    'fallback_parser': '',
    'ocr_enabled': False,
    'visual_enabled': False,
    'summary_enabled': False,
    'chunk_size': 2000,
    'chunk_overlap': 0,
    'external_model': False,
    'external_model_provider': '',
}

_BOOL_FIELDS = frozenset({
    'native_parser', 'ocr_enabled', 'visual_enabled', 'summary_enabled',
    'external_model',
})
_STRING_FIELDS = frozenset({'parser_engine', 'fallback_parser', 'external_model_provider'})
_INT_FIELDS = frozenset({'chunk_size', 'chunk_overlap', 'parent_chunk_size'})
_ALLOWED_FIELDS = _BOOL_FIELDS | _STRING_FIELDS | _INT_FIELDS

# These names are intentionally reserved.  They are not accepted as a loose
# pass-through even when a caller sends them nested in a JSON object: a process
# override cannot change authorization, safety gates, or resource quotas.
_FORBIDDEN_FIELDS = frozenset({
    'security_level', 'classification', 'skip_scan', 'scan_required',
    'review_required', 'resource_limits', 'quota', 'max_memory_bytes',
    'model_token', 'model_endpoint', 'api_key', 'secret', 'password',
    'credentials', 'authorization', 'allowed_hosts',
})
_INTERNAL_FIELDS = frozenset({'schema_version', 'config_revision', 'actual_parser', 'tokenizer_snapshot'})

SUPPORTED_PARSER_ENGINES = frozenset({
    'routing', 'builtin', 'text', 'docx', 'xlsx', 'xls', 'pdf', 'pdfplumber', 'mineru',
})


class ProcessConfigError(ValueError):
    """A client supplied an invalid or unsafe processing configuration."""

    def __init__(self, message, *, code='invalid_process_config', field=''):
        super().__init__(message)
        self.code = code
        self.field = field


def _as_mapping(value, *, field='process_config'):
    if value is None:
        return {}
    if hasattr(value, 'processing_config'):
        value = value.processing_config
    if not isinstance(value, Mapping):
        raise ProcessConfigError(
            f'{field} must be an object', field=field)
    return dict(value)


def _canonical_key(key):
    aliases = {
        'native': 'native_parser',
        'native_parser_enabled': 'native_parser',
        'parser': 'parser_engine',
        'engine': 'parser_engine',
        'ocr': 'ocr_enabled',
        'visual': 'visual_enabled',
        'summary': 'summary_enabled',
        'model_external': 'external_model',
    }
    return aliases.get(key, key)


def _flatten(value, *, allow_internal=False):
    """Return a shallow, canonical field mapping from accepted JSON shapes."""
    source = _as_mapping(value)
    flattened = {}
    for raw_key, raw_value in source.items():
        if not isinstance(raw_key, str):
            raise ProcessConfigError('Configuration keys must be strings')
        key = _canonical_key(raw_key)
        # These fields are added by the server after validation.  Accepting
        # them only when re-validating a frozen snapshot keeps digesting and
        # parser selection deterministic while still rejecting them from a
        # client override (which is handled by the caller before persistence).
        if key in _INTERNAL_FIELDS:
            if not allow_internal:
                raise ProcessConfigError(
                    f'Process override cannot set {key}',
                    code='process_config_forbidden', field=key)
            continue
        if raw_key in {'chunking', 'chunking_config'}:
            nested = _as_mapping(raw_value, field=raw_key)
            for nested_key, nested_value in nested.items():
                canonical = _canonical_key(nested_key)
                if canonical in _INT_FIELDS:
                    if canonical in flattened:
                        raise ProcessConfigError(
                            f'Duplicate process configuration field: {canonical}',
                            field=canonical)
                    flattened[canonical] = nested_value
                else:
                    # Keep the original key for a useful unknown/forbidden
                    # error below rather than silently dropping it.
                    flattened[nested_key] = nested_value
            continue
        if key in flattened:
            raise ProcessConfigError(
                f'Duplicate process configuration field: {key}', field=key)
        flattened[key] = raw_value
    return flattened


def _validate_field(key, value, config, *, allow_external_model=False):
    if key in _FORBIDDEN_FIELDS or any(
            marker in key.lower() for marker in ('secret', 'token', 'credential', 'password', 'api_key')):
        raise ProcessConfigError(
            f'Process override cannot set {key}',
            code='process_config_forbidden', field=key)
    if key not in _ALLOWED_FIELDS:
        raise ProcessConfigError(
            f'Unknown process configuration field: {key}', field=key)
    if key in _BOOL_FIELDS:
        if type(value) is not bool:
            raise ProcessConfigError(
                f'{key} must be boolean', field=key)
        if key == 'native_parser' and value is False:
            raise ProcessConfigError(
                'native_parser cannot be disabled',
                code='native_parser_required', field=key)
        if key == 'external_model' and value and not allow_external_model:
            raise ProcessConfigError(
                'external_model requires an approved external-model gate',
                code='external_model_not_allowed', field=key)
    elif key in _INT_FIELDS:
        if type(value) is not int:
            raise ProcessConfigError(f'{key} must be an integer', field=key)
        if key == 'chunk_size' and not 1 <= value <= 100_000:
            raise ProcessConfigError(
                'chunk_size must be between 1 and 100000', field=key)
        if key == 'parent_chunk_size' and not 1 <= value <= 100_000:
            raise ProcessConfigError('parent_chunk_size must be between 1 and 100000', field=key)
        if key == 'chunk_overlap' and not 0 <= value < config['chunk_size']:
            raise ProcessConfigError(
                'chunk_overlap must be between 0 and chunk_size - 1', field=key)
    else:
        if not isinstance(value, str):
            raise ProcessConfigError(f'{key} must be a string', field=key)
        if key == 'parser_engine':
            value = value.strip().lower()
            if value not in SUPPORTED_PARSER_ENGINES:
                raise ProcessConfigError(
                    f'Parser engine is unavailable: {value}',
                    code='parser_engine_unavailable', field=key)
        elif key == 'fallback_parser':
            value = value.strip().lower()
            if value == 'mineru':
                raise ProcessConfigError(
                    'MinerU requires an explicit parser selection',
                    code='external_parser_requires_selection', field=key)
            if value and value not in SUPPORTED_PARSER_ENGINES:
                raise ProcessConfigError(
                    f'Fallback parser is unavailable: {value}',
                    code='parser_engine_unavailable', field=key)
        elif key == 'external_model_provider':
            # Provider names are retained only for an explicitly approved
            # future gate.  A name alone never enables an external call.
            if value and not allow_external_model:
                raise ProcessConfigError(
                    'external_model_provider requires an approved external-model gate',
                    code='external_model_not_allowed', field=key)
    return value


def resolve_process_config(defaults=None, overrides=None, *, allow_external_model=False):
    """Merge and validate a knowledge-base config and one upload override.

    ``allow_external_model`` is intentionally false by default.  Callers that
    have a separately audited data-egress gate may opt in, but this function
    still requires an explicit provider and does not persist credentials.
    """
    # Stored defaults/snapshots may carry server-generated bookkeeping fields,
    # while a caller supplied override may not forge those fields.  Keeping the
    # distinction here prevents a user payload from being silently accepted and
    # dropped before it reaches the immutable task snapshot.
    base_values = _flatten(defaults, allow_internal=True)
    override_values = _flatten(overrides, allow_internal=False)
    config = dict(DEFAULT_PROCESS_CONFIG)

    for key, value in base_values.items():
        canonical = _canonical_key(key)
        # Defaults are validated by the same schema as user overrides; this
        # prevents an administrator typo from silently changing the contract.
        if canonical == 'external_model' and value is True and allow_external_model:
            pass
        config[canonical] = value

    # Validate defaults before merging overrides.  External model defaults are
    # permitted only when an explicit gate was provided by the caller.
    for key in list(config):
        value = config[key]
        if key == 'external_model' and value is True:
            if not allow_external_model:
                raise ProcessConfigError(
                    'external_model requires an approved external-model gate',
                    code='external_model_not_allowed', field=key)
            if not config.get('external_model_provider'):
                raise ProcessConfigError(
                    'external_model_provider is required',
                    code='external_model_provider_required', field='external_model_provider')
            continue
        # Ignore the synthetic default provider when the external path is off.
        config[key] = _validate_field(
            key, value, config,
            allow_external_model=allow_external_model)

    # Apply overrides one field at a time.  The explicit presence check is what
    # preserves false and zero; a truthiness merge would incorrectly lose both.
    # Validate the provider requirement after all fields are merged so JSON
    # object order cannot change whether an approved pair is accepted.
    for raw_key, raw_value in override_values.items():
        key = _canonical_key(raw_key)
        # A zero overlap is valid, while a zero chunk size is not.  Validate
        # against the candidate config so ordering cannot change semantics.
        candidate = dict(config)
        candidate[key] = raw_value
        value = _validate_field(
            key, raw_value, candidate,
            allow_external_model=allow_external_model)
        config[key] = value

    # Re-check cross-field constraints after every override has been applied;
    # this catches a chunk-size reduction that followed an overlap override.
    for key, value in config.items():
        if key == 'external_model' and value is True:
            continue
        config[key] = _validate_field(
            key, value, config,
            allow_external_model=allow_external_model)

    if config['external_model']:
        if not allow_external_model:
            raise ProcessConfigError(
                'external_model requires an approved external-model gate',
                code='external_model_not_allowed', field='external_model')
        if not config['external_model_provider']:
            raise ProcessConfigError(
                'external_model_provider is required',
                code='external_model_provider_required', field='external_model_provider')
    elif config['external_model_provider']:
        raise ProcessConfigError(
            'external_model_provider is set while external_model is disabled',
            code='external_model_provider_without_model', field='external_model_provider')

    config['schema_version'] = PROCESS_CONFIG_SCHEMA_VERSION
    if 'parent_chunk_size' in config and config['parent_chunk_size'] <= config['chunk_size']:
        raise ProcessConfigError('parent_chunk_size must exceed chunk_size', field='parent_chunk_size')
    original = _as_mapping(defaults)
    if 'tokenizer_snapshot' in original:
        from .tokenization import validate_tokenizer_snapshot
        try:
            config['tokenizer_snapshot'] = validate_tokenizer_snapshot(original['tokenizer_snapshot'])
        except ValueError as error:
            raise ProcessConfigError('Invalid frozen tokenizer', field='tokenizer_snapshot') from error
    return config


def parser_for_config(config, file_parser, *, available_engines=None,
                      allow_external_model=False):
    """Use MinerU for PDF; retain the existing local routes for other formats."""
    config = resolve_process_config(
        config, allow_external_model=allow_external_model)
    available = set(SUPPORTED_PARSER_ENGINES if available_engines is None else available_engines)
    requested = config['parser_engine']
    if file_parser in {'pdf', 'mineru'}:
        if requested not in {'routing', 'builtin', 'mineru'}:
            raise ProcessConfigError(
                'PDF requires the MinerU parser',
                code='parser_engine_unavailable', field='parser_engine')
        if config['fallback_parser']:
            raise ProcessConfigError(
                'PDF parser fallback is unavailable',
                code='parser_engine_unavailable', field='fallback_parser')
        if 'mineru' not in available:
            raise ProcessConfigError(
                'Parser engine is unavailable: mineru',
                code='parser_engine_unavailable', field='parser_engine')
        return 'mineru'
    actual = file_parser
    if requested not in {'routing', 'builtin'}:
        if requested == file_parser:
            actual = file_parser
        else:
            raise ProcessConfigError(
                f'Parser engine {requested} is unavailable for {file_parser}',
                code='parser_engine_unavailable', field='parser_engine')
    if actual not in available:
        fallback = config.get('fallback_parser')
        if fallback and fallback in available:
            if fallback in {'routing', 'builtin'}:
                return file_parser
            if fallback == file_parser:
                return fallback
        raise ProcessConfigError(
            f'Parser engine is unavailable: {actual}',
            code='parser_engine_unavailable', field='parser_engine')
    return actual


def process_config_digest(config):
    """Return a stable digest for a redacted, immutable configuration snapshot."""
    normalized = resolve_process_config(config)
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


# Names used in design notes and by callers that use the adjective form.
resolve_processing_config = resolve_process_config
apply_process_config_overrides = resolve_process_config
