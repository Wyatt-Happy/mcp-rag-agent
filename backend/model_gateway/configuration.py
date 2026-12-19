"""独立模型配置；API Key 仅加密保存，不进入配置快照。"""
import base64
import hashlib
import hmac
import json
import os
import re
import urllib.request
import urllib.error
from math import ceil
from time import monotonic
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import APIException

from identity.administration import current_administrator
from identity.mfa import guard_managed_identity
from identity.models import IdentityState

from .gateway import HTTPModelClient, _PrivateModelEndpoint, _private_model_opener, MAX_HEALTH_RESPONSE_BYTES
from .models import ModelAvailability, ModelBinding, ModelConfiguration, ModelConfigurationEvent
from .dependencies import (EMBEDDING_WRITE_PURPOSE, configuration_snapshot, embedding_write_snapshot,
                           select_chat_configuration, snapshot_is_current,
                           assert_configuration_current, ModelConfigurationChanged, _profile_digest)


PURPOSES = {'chat', 'embedding', 'rerank', 'classification', 'vision', 'graph'}
# Purposes an admin can configure and activate; 'graph' is the nightly
# knowledge-graph extraction model.
ACTIVE_PURPOSES = frozenset({'chat', 'embedding', 'classification', 'graph', 'rerank'})
if not settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
    PURPOSES.discard('graph')
    ACTIVE_PURPOSES = ACTIVE_PURPOSES.difference({'graph'})
FIELDS = {'label', 'purpose', 'provider', 'endpoint', 'model', 'model_revision',
          'quantization', 'tokenizer_version', 'timeout', 'secret_ref'}
EMBEDDING_GEMMA_FIELDS = {'embedding_policy', 'contract_sha256'}
EMBEDDING_GEMMA_POLICY = 'embeddinggemma2-text-v1'
EMBEDDING_GEMMA_SNAPSHOT = os.environ.get('MCP_RAG_EMBEDDING_REVISION', '').strip()
EMBEDDING_GEMMA_DIMENSION = 768
EMBEDDING_GEMMA_REGISTERED_OPTION = 'embeddinggemma-2-local'
EMBEDDING_GEMMA_GPU_CONTRACT = os.environ.get('MCP_RAG_EMBEDDING_WRITE_CONTRACT', '').strip()
EMBEDDING_GEMMA_REGISTERED_CONTRACTS = tuple(dict.fromkeys(
    value.strip() for value in os.environ.get('MCP_RAG_EMBEDDING_CONTRACTS', '').split(',') if value.strip()
))
if EMBEDDING_GEMMA_REGISTERED_CONTRACTS or EMBEDDING_GEMMA_GPU_CONTRACT:
    from django.core.exceptions import ImproperlyConfigured
    if (not re.fullmatch(r'[0-9a-f]{40}', EMBEDDING_GEMMA_SNAPSHOT)
            or any(not re.fullmatch(r'[0-9a-f]{64}', value) for value in EMBEDDING_GEMMA_REGISTERED_CONTRACTS)
            or EMBEDDING_GEMMA_GPU_CONTRACT and (
                not re.fullmatch(r'[0-9a-f]{64}', EMBEDDING_GEMMA_GPU_CONTRACT)
                or EMBEDDING_GEMMA_GPU_CONTRACT in EMBEDDING_GEMMA_REGISTERED_CONTRACTS)):
        raise ImproperlyConfigured('Invalid embedding revision or conflicting read/write contracts')


def registered_embedding_models():
    if not EMBEDDING_GEMMA_REGISTERED_CONTRACTS:
        return []
    return [{'id': EMBEDDING_GEMMA_REGISTERED_OPTION,
             'label': 'EmbeddingGemma 2（本地已登记）',
             'models': ['eg2-' + contract for contract in EMBEDDING_GEMMA_REGISTERED_CONTRACTS]}]


def credential_cipher():
    # Use the deployed application secret with a separate derivation domain.
    return Fernet(base64.urlsafe_b64encode(hmac.new(settings.SECRET_KEY.encode(),
        b'mcp-rag/model-credentials/v1', hashlib.sha256).digest()))


@sensitive_variables('encrypted')
def saved_api_key(profile_id, endpoint, *, purpose=None):
    profile = ModelConfiguration.objects.get(pk=profile_id)
    if (profile.configuration['endpoint'].rstrip('/') != endpoint.rstrip('/')
            or purpose is not None and profile.purpose != purpose):
        raise ValueError('地址已更改，请重新输入 API Key')
    encrypted = profile.encrypted_api_key
    try:
        return credential_cipher().decrypt(bytes(encrypted)).decode() if encrypted else ''
    except InvalidToken:
        raise ValueError('Model credential is unavailable') from None


@sensitive_variables('api_key', 'payload')
def _read_model_catalog(endpoint, api_key, *, deadline=None):
    if (not isinstance(api_key, str) or len(api_key) > 4096
            or any(ord(character) < 32 for character in api_key)):
        raise ValueError('Invalid API key')
    if not isinstance(endpoint, str) or len(endpoint) > 500:
        raise ValueError('Invalid endpoint')
    # Catalog and generation share the existing endpoint/transport policy.
    client = HTTPModelClient(endpoint, model='catalog-probe')
    url = client._url('models', api=True)
    opener = _private_model_opener()
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + api_key} if api_key else {})
    timeout = 10 if deadline is None else min(10, deadline - monotonic())
    if timeout <= 0:
        raise TimeoutError('Model catalog deadline exceeded')
    with opener.open(request, timeout=timeout) as response:
        if deadline is None:
            body = response.read(MAX_HEALTH_RESPONSE_BYTES + 1)
        else:
            body = bytearray()
            while len(body) <= MAX_HEALTH_RESPONSE_BYTES:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError('Model catalog deadline exceeded')
                stream_socket = getattr(getattr(getattr(response, 'fp', None), 'raw', None), '_sock', None)
                if stream_socket is not None:
                    stream_socket.settimeout(remaining)
                part = getattr(response, 'read1', response.read)(
                    min(8192, MAX_HEALTH_RESPONSE_BYTES + 1 - len(body)))
                if monotonic() >= deadline:
                    raise TimeoutError('Model catalog deadline exceeded')
                if not part:
                    break
                body.extend(part)
    if len(body) > MAX_HEALTH_RESPONSE_BYTES:
        raise ValueError('Model catalog too large')
    payload = json.loads(body)
    rows = payload.get('data')
    if not isinstance(rows, list) or deadline is not None and len(rows) > 256:
        raise ValueError('Invalid model catalog')
    records = {}
    excluded = {'embedding', 'embeddings', 'rerank', 'reranking', 'image', 'image-generation'}
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get('id'), str)
                or not 0 < len(row['id']) <= 128
                or any(ord(character) < 32 for character in row['id'])):
            continue
        eligible = not any(isinstance(row.get(field), str) and row[field].strip().lower() in excluded
                           for field in ('type', 'task'))
        records[row['id']] = records.get(row['id'], True) and eligible
    if not records:
        raise ValueError('Empty model catalog')
    return dict(sorted(records.items()))


@sensitive_variables('api_key', 'client')
def probe_models(endpoint, api_key, *, purpose='chat', model=None):
    try:
        if (purpose not in ACTIVE_PURPOSES
                or model is not None and (not isinstance(model, str) or not 0 < len(model) <= 128
                    or any(ord(character) < 32 for character in model))):
            raise ValueError('Invalid model probe')
        registered = [model_id for option in registered_embedding_models() for model_id in option['models']]
        if purpose == 'embedding' and (model == EMBEDDING_GEMMA_REGISTERED_OPTION or model in registered):
            from .embeddings import EMBEDDING_PROBE_TEXT, HTTPEmbeddingClient
            candidates = registered if model == EMBEDDING_GEMMA_REGISTERED_OPTION else [model]
            deadline = monotonic() + 30
            for candidate in candidates:
                values = _registered_embedding_configuration(endpoint, candidate)
                client = HTTPEmbeddingClient(values['endpoint'], model=values['model'],
                    provider=values['provider'], token=api_key, timeout=values['timeout'],
                    embedding_policy=values['embedding_policy'], contract_sha256=values['contract_sha256'])
                try:
                    client(EMBEDDING_PROBE_TEXT, input_type='query', deadline=deadline)
                except RuntimeError as error:
                    # A different registered generation may reject this model.
                    # Never retry a successful response with mismatched evidence.
                    if str(error) == 'embedding_upstream_unavailable':
                        continue
                    raise
                return [candidate]
            raise ValueError('Registered embedding service unavailable')
        return list(_read_model_catalog(endpoint, api_key))
    except (urllib.error.URLError, OSError, ValueError, TypeError, AttributeError, RuntimeError) as error:
        if isinstance(error, urllib.error.HTTPError):
            error.close()
        raise ValueError('无法验证模型服务，请检查地址、API Key 和服务状态') from None


def _normalized_chat_endpoint(endpoint):
    client = HTTPModelClient(endpoint, model='catalog-probe')
    parsed = urlparse(client._url('models', api=True))
    host = parsed.hostname.lower()
    if ':' in host:
        host = '[' + host + ']'
    if parsed.port is not None and parsed.port != (443 if parsed.scheme == 'https' else 80):
        host += ':' + str(parsed.port)
    return parsed._replace(netloc=host, path=parsed.path.rsplit('/', 1)[0], params='').geturl()


def _require_chat_administrator(actor, *, lock=False):
    operator = require_operator(actor, lock=lock)
    # Keep the original session revision; a freshly loaded user would lose it.
    if current_administrator(actor) is None:
        raise PermissionError('Model configuration permission required')
    return operator


def _chat_initialization_error(status, models=(), attempts=()):
    detail = ('Model binding changed; refresh before switching' if status == 409
              else 'Chat model initialization unavailable')
    body = {'detail': detail}
    if status == 503:
        body.update(models=list(models), attempts=list(attempts))
    error = APIException(body)
    error.status_code = status
    return error


@transaction.atomic
def _record_chat_initialization_failure(actor):
    operator = _require_chat_administrator(actor, lock=True)
    binding = ModelBinding.objects.select_for_update().filter(purpose='chat').first()
    ModelConfigurationEvent.objects.create(actor=operator, purpose='chat', action='auto_failed',
                                           revision=binding.revision if binding else 0)


@sensitive_variables('api_key')
def _probe_chat_stream(endpoint, api_key, model, deadline, *, cancel=False, provider='vllm'):
    # poll closes on done/error; finally may close again after its join times
    # out. Reserve both two-second joins inside the fifteen-second budget.
    request_deadline = min(deadline, monotonic() + 15)
    read_deadline = request_deadline - 4
    stream = None
    reason = 'incomplete'
    received = False
    try:
        remaining = read_deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError('Model probe deadline exceeded')
        client = HTTPModelClient(endpoint, provider=provider, model=model, token=api_key, timeout=max(1, ceil(remaining)))
        # Reasoning tokens may be counted before the first visible reply.
        stream = client.stream('Reply with the single word OK.', max_tokens=128)
        while True:
            remaining = read_deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError('Model probe deadline exceeded')
            try:
                part = stream.poll(timeout=min(0.1, remaining))
            except StopIteration:
                reason = 'available' if received and not cancel else 'incomplete'
                break
            if monotonic() >= read_deadline:
                raise TimeoutError('Model probe deadline exceeded')
            if isinstance(part, str) and part.strip():
                received = True
                if cancel:
                    reason = 'available'
                    break
            elif part is not None and not isinstance(part, str):
                reason = 'unavailable'
                break
    except TimeoutError:
        reason = 'timeout'
    except RuntimeError as error:
        reason = 'incomplete' if str(error) == 'model_incomplete_response' else 'unavailable'
    except (urllib.error.URLError, OSError, ValueError, TypeError):
        reason = 'unavailable'
    finally:
        if stream is not None:
            try:
                stream.close()
            except (RuntimeError, OSError, ValueError):
                reason = 'cancel_failed' if cancel else 'unavailable'
    if monotonic() > request_deadline:
        reason = 'timeout'
    return reason


@sensitive_variables('payload', 'api_key')
def initialize_chat_configuration(actor, payload):
    deadline = monotonic() + 75
    _require_chat_administrator(actor)
    if not isinstance(payload, dict) or set(payload) != {'endpoint', 'api_key', 'expected_revision'}:
        raise ValueError('Invalid automatic model configuration')
    expected_revision = payload['expected_revision']
    api_key = payload['api_key']
    if (type(expected_revision) is not int or expected_revision < 0
            or not isinstance(api_key, str) or len(api_key) > 4096
            or any(ord(character) < 32 for character in api_key)
            or not isinstance(payload['endpoint'], str) or len(payload['endpoint']) > 500):
        raise ValueError('Invalid automatic model configuration')
    endpoint = _normalized_chat_endpoint(payload['endpoint'])
    preferences = getattr(settings, 'MCP_RAG_CHAT_MODEL_PREFERENCES', ())
    if (not isinstance(preferences, (tuple, list)) or len(preferences) > 256
            or any(not isinstance(model, str) or not 0 < len(model) <= 128
                   or any(ord(character) < 32 for character in model) for model in preferences)):
        raise ValueError('Invalid deployment model preferences')
    current = current_configuration()
    if current.get('binding_revision', 0) != expected_revision:
        _record_chat_initialization_failure(actor)
        raise _chat_initialization_error(409)
    models, attempts = [], []
    try:
        records = _read_model_catalog(endpoint, api_key, deadline=min(deadline, monotonic() + 10))
    except (urllib.error.URLError, OSError, ValueError, TypeError, AttributeError) as error:
        if isinstance(error, urllib.error.HTTPError):
            error.close()
        _record_chat_initialization_failure(actor)
        raise _chat_initialization_error(503) from None
    models = list(records)
    order = []
    try:
        if _normalized_chat_endpoint(current.get('endpoint')) == endpoint:
            order.append(current.get('model'))
    except (ValueError, TypeError, AttributeError):
        pass
    order.extend(preferences)
    order.extend(models)
    candidates = list(dict.fromkeys(model for model in order if records.get(model)))[:3]
    selected = None
    for model in candidates:
        reason = _probe_chat_stream(endpoint, api_key, model, deadline)
        attempt = {'model': model, 'status': 'passed' if reason == 'available' else 'failed', 'reason': reason}
        attempts.append(attempt)
        if reason == 'available':
            if _probe_chat_stream(endpoint, api_key, model, deadline, cancel=True) == 'available':
                selected = model
            else:
                attempt.update(status='failed', reason='cancel_failed')
            break
        if monotonic() >= deadline:
            break
    if selected is None or monotonic() >= deadline:
        _record_chat_initialization_failure(actor)
        raise _chat_initialization_error(503, models, attempts)
    try:
        with transaction.atomic():
            operator = _require_chat_administrator(actor, lock=True)
            binding, _ = ModelBinding.objects.get_or_create(purpose='chat')
            binding = ModelBinding.objects.select_for_update().get(pk=binding.pk)
            if binding.revision != expected_revision:
                raise _chat_initialization_error(409)
            profile = create_configuration(actor, {'endpoint': endpoint, 'api_key': api_key, 'model': selected})
            retired = _retired_configuration('chat')
            _open_verified_profile(profile)
            binding.profile = profile
            binding.revision += 1
            binding.save(update_fields=['profile', 'revision'])
            ModelConfigurationEvent.objects.create(actor=operator, profile=profile, purpose='chat',
                                                   action='activate', revision=binding.revision)
            _retire_previous(retired, profile.pk, 'chat')
    except APIException:
        _record_chat_initialization_failure(actor)
        raise
    return {'purpose': 'chat', 'profile_id': profile.pk, 'model': selected, 'endpoint': endpoint,
            'binding_revision': binding.revision, 'models': models, 'attempts': attempts, 'cancellation': 'closed'}


def require_operator(actor, *, lock=False):
    query = get_user_model().objects.filter(pk=getattr(actor, 'pk', None), is_active=True)
    if lock:
        query = query.select_for_update()
    operator = guard_managed_identity(query, actor).first()
    if operator is None:
        raise PermissionError('Model configuration permission required')
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is True:
        revision = getattr(actor, '_identity_revision', None)
        if type(revision) is not int or revision < 1 or current_administrator(actor) is None:
            raise PermissionError('Model configuration permission required')
    elif not operator.has_perm('model_gateway.manage_modelconfiguration'):
        raise PermissionError('Model configuration permission required')
    if hasattr(actor, '_identity_revision') and not IdentityState.objects.filter(
            user=operator, revision=actor._identity_revision).exists():
        raise PermissionError('Model configuration permission required')
    return operator


def validate_configuration(payload):
    if not isinstance(payload, dict):
        raise ValueError('Invalid model configuration fields')
    fields = FIELDS | EMBEDDING_GEMMA_FIELDS if payload.get('provider') == 'sentence_transformers' else FIELDS
    if set(payload) != fields:
        raise ValueError('Invalid model configuration fields')
    if any(not isinstance(payload[key], str) or len(payload[key]) > (500 if key == 'endpoint' else 128)
           or any(ord(character) < 32 for character in payload[key]) for key in fields - {'timeout'}):
        raise ValueError('Invalid model configuration value')
    if type(payload['timeout']) is not int or not 1 <= payload['timeout'] <= 300:
        raise ValueError('Invalid model endpoint configuration')
    if (not payload['label'].strip() or len(payload['label']) > 100
            or payload['purpose'] not in PURPOSES or not payload['model_revision'].strip()
            or not payload['tokenizer_version'].strip() or not payload['quantization'].strip()):
        raise ValueError('Model version metadata is required')
    if payload['secret_ref'] and not re.fullmatch(r'MCP_RAG_MODEL_SECRET_[A-Z0-9_]{1,80}', payload['secret_ref']):
        raise ValueError('Only managed model secret references are permitted')
    if payload['provider'] == 'sentence_transformers':
        precision = 'bf16' if payload['contract_sha256'] == EMBEDDING_GEMMA_GPU_CONTRACT else 'fp32'
        if (not EMBEDDING_GEMMA_SNAPSHOT
                or payload['contract_sha256'] not in (*EMBEDDING_GEMMA_REGISTERED_CONTRACTS, EMBEDDING_GEMMA_GPU_CONTRACT)
                or payload['purpose'] != 'embedding' or payload['embedding_policy'] != EMBEDDING_GEMMA_POLICY
                or not re.fullmatch(r'[0-9a-f]{64}', payload['contract_sha256'])
                or payload['model'] != 'eg2-' + payload['contract_sha256']
                or payload['model_revision'] != EMBEDDING_GEMMA_SNAPSHOT
                or payload['tokenizer_version'] != EMBEDDING_GEMMA_SNAPSHOT
                or payload['quantization'] != precision):
            raise ValueError('Invalid embedding policy configuration')
        _PrivateModelEndpoint(payload['endpoint'], provider=payload['provider'], model=payload['model'],
                              timeout=payload['timeout'])
    else:
        HTTPModelClient(payload['endpoint'], provider=payload['provider'], model=payload['model'],
                        timeout=payload['timeout'])
    return dict(payload)


def _is_embedding_write_profile(profile):
    values = profile.configuration
    return (bool(EMBEDDING_GEMMA_GPU_CONTRACT) and profile.purpose == 'embedding' and isinstance(values, dict)
            and values.get('provider') == 'sentence_transformers'
            and values.get('contract_sha256') == EMBEDDING_GEMMA_GPU_CONTRACT
            and values.get('quantization') == 'bf16')


class ManagedEmbedding(ModelConfigurationChanged):
    """An ordinary editor cannot change an independently managed index writer."""


def require_editable_purpose(purpose):
    if purpose == 'embedding' and ModelBinding.objects.filter(purpose=EMBEDDING_WRITE_PURPOSE).exists():
        raise ManagedEmbedding('embedding_managed')


def probe_current_embedding(actor):
    """Check the current writer with synthetic input only. Never activate or save a profile."""
    from .embeddings import EMBEDDING_PROBE_TEXT, embedding_client_from_configuration

    require_operator(actor)
    snapshot = embedding_write_snapshot()
    if snapshot.get('selection_mode') != EMBEDDING_WRITE_PURPOSE:
        raise ModelConfigurationChanged('model_changed')
    client = embedding_client_from_configuration(snapshot)
    for kind in ('query', 'document'):
        client(EMBEDDING_PROBE_TEXT, input_type=kind)
        require_operator(actor)
        assert_configuration_current(snapshot, 'embedding')
    return snapshot['label']


def _registered_embedding_configuration(endpoint, model):
    if not any(model in option['models'] for option in registered_embedding_models()):
        raise ValueError('Unknown registered embedding model')
    return validate_configuration({
        'label': 'EmbeddingGemma 2（本地已登记）', 'purpose': 'embedding',
        'provider': 'sentence_transformers', 'endpoint': endpoint, 'model': model,
        'model_revision': EMBEDDING_GEMMA_SNAPSHOT, 'tokenizer_version': EMBEDDING_GEMMA_SNAPSHOT,
        'quantization': 'fp32', 'timeout': 30, 'secret_ref': '',
        'embedding_policy': EMBEDDING_GEMMA_POLICY, 'contract_sha256': model[4:],
    })


@transaction.atomic
@sensitive_variables('payload', 'api_key', 'encrypted')
def create_configuration(actor, payload, *, api_key='', from_workspace=False):
    operator = require_operator(actor, lock=True)
    if from_workspace and isinstance(payload, dict):
        require_editable_purpose(payload.get('purpose'))
    encrypted = b''
    if isinstance(payload, dict) and set(payload) <= {'endpoint', 'model', 'api_key', 'profile_id', 'purpose'}:
        if api_key:
            raise ValueError('Pass the API key with the endpoint settings')
        purpose = payload.get('purpose', 'chat')
        if purpose not in ACTIVE_PURPOSES:
            raise ValueError('Invalid model purpose')
        api_key = payload.get('api_key', '')
        if (not isinstance(api_key, str) or len(api_key) > 4096
                or any(ord(character) < 32 for character in api_key)):
            raise ValueError('Invalid API key')
        if api_key:
            encrypted = credential_cipher().encrypt(api_key.encode())
        elif payload.get('profile_id'):
            previous = ModelConfiguration.objects.get(pk=payload['profile_id'])
            if previous.configuration['endpoint'] != payload.get('endpoint') or previous.purpose != purpose:
                raise ValueError('地址已更改，请重新输入 API Key')
            encrypted = bytes(previous.encrypted_api_key)
        if payload.get('model') == EMBEDDING_GEMMA_REGISTERED_OPTION:
            raise ValueError('Verify the registered embedding model before saving')
        if purpose == 'embedding' and any(payload.get('model') in option['models'] for option in registered_embedding_models()):
            payload = _registered_embedding_configuration(payload.get('endpoint'), payload['model'])
        else:
            payload = {'endpoint': payload.get('endpoint'), 'model': payload.get('model'),
                'label': str(payload.get('model', ''))[:100], 'purpose': purpose, 'provider': 'vllm',
                'model_revision': 'service-managed', 'quantization': 'service-managed',
                'tokenizer_version': 'service-managed',
                # Graph extraction runs in the background; reasoning models need minutes.
                'timeout': 300 if purpose == 'graph' else 60, 'secret_ref': ''}
    values = validate_configuration(payload)
    if not encrypted and api_key != '':
        if (not isinstance(api_key, str) or len(api_key) > 4096
                or any(ord(character) < 32 for character in api_key) or values['secret_ref']):
            raise ValueError('Invalid API key')
        encrypted = credential_cipher().encrypt(api_key.encode())
    profile = ModelConfiguration.objects.create(label=values['label'], purpose=values['purpose'],
        configuration=values, encrypted_api_key=encrypted, created_by=operator)
    ModelConfigurationEvent.objects.create(actor=operator, profile=profile,
                                           purpose=profile.purpose, action='create')
    return profile


def deployment_configuration():
    return {'provider': settings.MCP_RAG_MODEL_PROVIDER, 'endpoint': settings.MCP_RAG_MODEL_ENDPOINT,
            'model': settings.MCP_RAG_MODEL_NAME, 'timeout': settings.MCP_RAG_MODEL_TIMEOUT_SECONDS,
            'secret_ref': 'MCP_RAG_MODEL_TOKEN', 'model_revision': settings.MCP_RAG_MODEL_REVISION,
            'quantization': settings.MCP_RAG_MODEL_QUANTIZATION,
            'tokenizer_version': settings.MCP_RAG_MODEL_TOKENIZER_VERSION,
            'profile_id': None, 'binding_revision': 0}


def current_configuration(purpose='chat'):
    if purpose == 'graph' and not settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
        return {'disabled': True}
    binding = ModelBinding.objects.select_related('profile').filter(purpose=purpose).first()
    if binding is None:
        return deployment_configuration() if purpose == 'chat' else {'disabled': True}
    if binding.profile is None:
        return {'disabled': True, 'binding_revision': binding.revision}
    return {**binding.profile.configuration, 'profile_id': binding.profile_id,
            'binding_revision': binding.revision}


@sensitive_variables('token')
def client_from_configuration(configuration, *, timeout=None):
    if configuration.get('disabled') or not configuration.get('endpoint'):
        return None
    if configuration.get('provider') == 'sentence_transformers':
        validate_configuration({key: value for key, value in configuration.items()
                                if key not in {'profile_id', 'binding_revision', 'dependency_digest',
                                               'availability_revision', 'selection_mode'}})
    secret_ref = configuration.get('secret_ref', '')
    if configuration.get('dependency_digest'):
        assert_configuration_current(configuration, configuration.get('purpose', 'chat'))
        if configuration.get('profile_id'):
            secret_ref = ModelConfiguration.objects.get(pk=configuration['profile_id']).configuration.get('secret_ref', '')
        elif configuration.get('selection_mode') == 'binding':
            secret_ref = 'MCP_RAG_MODEL_TOKEN'
    token = (settings.MCP_RAG_MODEL_TOKEN if secret_ref == 'MCP_RAG_MODEL_TOKEN'
             else os.environ.get(secret_ref, '') if secret_ref else '')
    if configuration.get('profile_id') and not secret_ref:
        token = saved_api_key(configuration['profile_id'], configuration['endpoint'])
    if secret_ref and secret_ref != 'MCP_RAG_MODEL_TOKEN' and not token:
        raise ValueError('Model credential reference is unavailable')
    if timeout is None:
        timeout = configuration['timeout']
    if configuration['provider'] == 'sentence_transformers':
        from .embeddings import HTTPEmbeddingClient
        client = HTTPEmbeddingClient(configuration['endpoint'], provider=configuration['provider'],
            model=configuration['model'], timeout=timeout, token=token,
            embedding_policy=configuration['embedding_policy'], contract_sha256=configuration['contract_sha256'])
    elif configuration.get('purpose') == 'rerank':
        from .rerank import HTTPRerankClient
        client = HTTPRerankClient(configuration['endpoint'], provider=configuration['provider'],
                                  model=configuration['model'], timeout=timeout, token=token)
    else:
        client = HTTPModelClient(configuration['endpoint'], provider=configuration['provider'],
                                 model=configuration['model'], timeout=timeout, token=token)
    client.configuration = {key: value for key, value in configuration.items() if key != 'secret_ref'}
    return client


@sensitive_variables('client', 'profile_credentials')
def _verify_profile(actor, profile):
    if profile.purpose not in ACTIVE_PURPOSES:
        raise ValueError('Purpose requires its own validated pipeline')
    validate_configuration(profile.configuration)
    if profile.configuration['purpose'] != profile.purpose:
        raise ValueError('Invalid model purpose')
    if profile.purpose == 'embedding':
        from .embeddings import EMBEDDING_PROBE_TEXT, embedding_client_from_configuration
        snapshot = {key: value for key, value in {**profile.configuration,
            'profile_id': profile.pk, 'binding_revision': 0}.items()
            if key != 'secret_ref'}
        try:
            client = embedding_client_from_configuration(snapshot)
            if profile.configuration['provider'] == 'sentence_transformers':
                client(EMBEDDING_PROBE_TEXT, input_type='query')
                if _is_embedding_write_profile(profile):
                    client(EMBEDDING_PROBE_TEXT, input_type='document')
            else:
                client(EMBEDDING_PROBE_TEXT)
        except (ValueError, RuntimeError, TimeoutError):
            raise ValueError('Configured embedding model is unavailable') from None
    elif profile.purpose == 'chat':
        client = client_from_configuration({**profile.configuration, 'profile_id': profile.pk})
        if client is None:
            raise ValueError('Configured chat model is unavailable')
        deadline = monotonic() + 30
        if _probe_chat_stream(client.endpoint, client.token, client.model, deadline,
                              provider=client.provider) != 'available':
            raise ValueError('Configured chat model streaming is unavailable')
        # Check the human/session again before a second synthetic request.
        require_operator(actor)
        if _probe_chat_stream(client.endpoint, client.token, client.model, deadline,
                              cancel=True, provider=client.provider) != 'available':
            raise ValueError('Configured chat model cancellation is unavailable')
    elif profile.purpose == 'rerank':
        from .rerank import RERANK_PROBE_DOCUMENTS, RERANK_PROBE_QUERY
        client = client_from_configuration({**profile.configuration, 'profile_id': profile.pk})
        try:
            client.rerank(RERANK_PROBE_QUERY, list(RERANK_PROBE_DOCUMENTS), timeout=30)
        except (ValueError, RuntimeError):
            raise ValueError('Configured rerank model is unavailable') from None
    else:
        client = client_from_configuration({**profile.configuration, 'profile_id': profile.pk})
        if client is None or not client.check_model_available():
            raise ValueError('Configured model is unavailable')


def _open_verified_profile(profile, *, embedding_write=False):
    if profile.purpose != 'chat' and not (embedding_write and _is_embedding_write_profile(profile)):
        return None
    availability, _ = ModelAvailability.objects.get_or_create(profile=profile)
    availability = ModelAvailability.objects.select_for_update().get(pk=availability.pk)
    availability.is_open = True
    availability.revision += 1
    availability.verified_digest = _profile_digest(profile)
    availability.verified_at = timezone.now()
    availability.save(update_fields=['is_open', 'revision', 'verified_digest', 'verified_at'])
    return availability


def _retired_configuration(purpose):
    """Identify old work even when its credential is no longer decryptable."""
    retired = {key: value for key, value in current_configuration(purpose).items() if key != 'secret_ref'}
    if purpose == 'chat' and retired.get('profile_id'):
        availability = ModelAvailability.objects.filter(profile_id=retired['profile_id']).first()
        retired['availability_revision'] = availability.revision if availability else 0
    return retired


def _retire_previous(snapshot, next_profile_id, purpose):
    if snapshot.get('disabled') and purpose != 'embedding':
        return
    if purpose == 'chat' and snapshot.get('profile_id') and snapshot.get('profile_id') != next_profile_id:
        previous = ModelAvailability.objects.select_for_update().filter(profile_id=snapshot['profile_id']).first()
        if previous is not None:
            previous.is_open = False
            previous.revision += 1
            previous.save(update_fields=['is_open', 'revision'])
    from conversation.model_invalidation import invalidate_configuration_dependents
    invalidate_configuration_dependents(snapshot, purpose)


@sensitive_variables('profile_credentials')
def activate_configuration(actor, profile_id, expected_revision, *, from_workspace=False):
    require_operator(actor)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('Invalid binding revision')
    profile = ModelConfiguration.objects.get(pk=profile_id)
    if from_workspace:
        require_editable_purpose(profile.purpose)
    if _is_embedding_write_profile(profile):
        raise ValueError('This embedding profile requires the separate write binding')
    revision = ModelBinding.objects.filter(purpose=profile.purpose).values_list('revision', flat=True).first()
    if (revision if revision is not None else 0) != expected_revision:
        raise ValueError('Model binding changed; refresh before switching')
    profile_configuration, profile_credentials = dict(profile.configuration), bytes(profile.encrypted_api_key)
    _verify_profile(actor, profile)
    with transaction.atomic():
        operator = require_operator(actor, lock=True)
        if from_workspace:
            # A writer may have been enabled while probing the ordinary profile.
            require_editable_purpose(profile.purpose)
        current_profile = ModelConfiguration.objects.select_for_update().get(pk=profile.pk)
        if (current_profile.purpose != profile.purpose
                or current_profile.configuration != profile_configuration
                or bytes(current_profile.encrypted_api_key) != profile_credentials):
            raise ValueError('Model configuration changed; refresh before switching')
        binding, _ = ModelBinding.objects.get_or_create(purpose=profile.purpose)
        binding = ModelBinding.objects.select_for_update().get(pk=binding.pk)
        if binding.revision != expected_revision:
            raise ValueError('Model binding changed; refresh before switching')
        retired = _retired_configuration(profile.purpose)
        availability = ModelAvailability.objects.filter(profile=profile).first()
        if binding.profile_id == profile.pk and (profile.purpose != 'chat' or availability is not None
                and availability.is_open and availability.verified_digest == _profile_digest(profile)):
            return binding
        _open_verified_profile(profile)
        binding.profile = profile
        binding.revision += 1
        binding.save(update_fields=['profile', 'revision'])
        ModelConfigurationEvent.objects.create(actor=operator, profile=profile,
            purpose=profile.purpose, action='activate', revision=binding.revision)
        _retire_previous(retired, profile.pk, profile.purpose)
        return binding


@sensitive_variables('before')
def activate_embedding_write_configuration(actor, profile_id, expected_revision):
    """Admit or disable the private writer independently of the legacy reader."""
    require_operator(actor)
    if (type(expected_revision) is not int or expected_revision < 0
            or profile_id is not None and (type(profile_id) is not int or profile_id <= 0)):
        raise ValueError('Invalid embedding write binding revision or profile')
    if profile_id is not None:
        profile = ModelConfiguration.objects.get(pk=profile_id, purpose='embedding')
        if not _is_embedding_write_profile(profile):
            raise ValueError('Unsupported embedding write profile')
        before = dict(profile.configuration), bytes(profile.encrypted_api_key)
        _verify_profile(actor, profile)
    with transaction.atomic():
        operator = require_operator(actor, lock=True)
        binding, _ = ModelBinding.objects.get_or_create(purpose=EMBEDDING_WRITE_PURPOSE)
        binding = ModelBinding.objects.select_for_update().get(pk=binding.pk)
        if binding.revision != expected_revision:
            raise ModelConfigurationChanged('embedding_write_binding_changed')
        if profile_id is not None:
            profile = ModelConfiguration.objects.select_for_update().get(pk=profile_id, purpose='embedding')
            if before != (profile.configuration, bytes(profile.encrypted_api_key)):
                raise ModelConfigurationChanged('model_changed')
            availability = ModelAvailability.objects.filter(profile=profile, is_open=True).first()
            if (binding.profile_id == profile_id and availability is not None
                    and hmac.compare_digest(availability.verified_digest, _profile_digest(profile))):
                return binding
            _open_verified_profile(profile, embedding_write=True)
        elif binding.profile_id is None and binding.revision > 0:
            return binding
        binding.profile_id = profile_id
        binding.revision += 1
        binding.save(update_fields=['profile', 'revision'])
        ModelConfigurationEvent.objects.create(actor=operator, profile_id=profile_id,
            purpose=EMBEDDING_WRITE_PURPOSE, action='activate' if profile_id else 'disable', revision=binding.revision)
        return binding


def open_configuration(actor, profile_id, expected_revision):
    require_operator(actor)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('Invalid availability revision')
    profile = ModelConfiguration.objects.get(pk=profile_id, purpose='chat')
    before = (dict(profile.configuration), bytes(profile.encrypted_api_key))
    _verify_profile(actor, profile)
    with transaction.atomic():
        operator = require_operator(actor, lock=True)
        profile = ModelConfiguration.objects.select_for_update().get(pk=profile.pk)
        if before != (profile.configuration, bytes(profile.encrypted_api_key)):
            raise ModelConfigurationChanged('model_changed')
        availability, _ = ModelAvailability.objects.get_or_create(profile=profile)
        availability = ModelAvailability.objects.select_for_update().get(pk=availability.pk)
        if availability.revision != expected_revision:
            raise ModelConfigurationChanged('model_changed')
        if not availability.is_open or availability.verified_digest != _profile_digest(profile):
            previously_open = availability.is_open
            previous_revision = availability.revision
            availability = _open_verified_profile(profile)
            ModelConfigurationEvent.objects.create(actor=operator, profile=profile, purpose='chat',
                action='open', revision=availability.revision)
            if previously_open:
                from conversation.model_invalidation import invalidate_configuration_dependents
                invalidate_configuration_dependents({
                    'profile_id': profile.pk, 'availability_revision': previous_revision}, 'chat')
        return availability


@transaction.atomic
def disable_configuration(actor, profile_id, expected_revision, *, from_workspace=False):
    operator = require_operator(actor, lock=True)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('Invalid availability revision')
    profile = ModelConfiguration.objects.get(pk=profile_id)
    if from_workspace:
        require_editable_purpose(profile.purpose)
    if profile.purpose not in ACTIVE_PURPOSES:
        raise ValueError('Invalid model purpose')
    binding = ModelBinding.objects.select_for_update().filter(purpose=profile.purpose).first()
    if profile.purpose != 'chat':
        if binding is None or binding.profile_id != profile.pk or binding.revision != expected_revision:
            raise ModelConfigurationChanged('model_changed')
        retired = _retired_configuration(profile.purpose)
        binding.profile = None
        binding.revision += 1
        binding.save(update_fields=['profile', 'revision'])
        ModelConfigurationEvent.objects.create(actor=operator, profile=profile,
            purpose=profile.purpose, action='disable', revision=binding.revision)
        from conversation.model_invalidation import invalidate_configuration_dependents
        invalidate_configuration_dependents(retired, profile.purpose)
        return binding
    availability, _ = ModelAvailability.objects.get_or_create(profile=profile)
    availability = ModelAvailability.objects.select_for_update().get(pk=availability.pk)
    if availability.revision != expected_revision:
        raise ModelConfigurationChanged('model_changed')
    # Stopping an unavailable or credential-invalid profile must not need a
    # usable client/key. The immutable profile ID identifies its dependents.
    retired = {'profile_id': profile.pk, 'availability_revision': availability.revision}
    if not availability.is_open and (binding is None or binding.profile_id != profile.pk):
        return availability
    availability.is_open = False
    availability.revision += 1
    availability.save(update_fields=['is_open', 'revision'])
    if binding is not None and binding.profile_id == profile.pk:
        binding.profile = None
        binding.revision += 1
        binding.save(update_fields=['profile', 'revision'])
    ModelConfigurationEvent.objects.create(actor=operator, profile=profile, purpose='chat',
        action='disable', revision=availability.revision)
    from conversation.model_invalidation import invalidate_configuration_dependents
    invalidate_configuration_dependents(retired, 'chat')
    return availability
