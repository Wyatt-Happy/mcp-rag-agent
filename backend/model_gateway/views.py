"""同源受管模型配置接口。"""
from itertools import islice

from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .configuration import (ACTIVE_PURPOSES, activate_configuration, create_configuration, require_operator,
    probe_models, saved_api_key, current_configuration, initialize_chat_configuration,
    open_configuration, disable_configuration, select_chat_configuration, ModelConfigurationChanged,
    registered_embedding_models, _is_embedding_write_profile, ManagedEmbedding,
    probe_current_embedding, require_editable_purpose)
from .dependencies import EMBEDDING_WRITE_PURPOSE, effective_embedding
from .models import ModelAvailability, ModelBinding, ModelConfiguration


@never_cache
@sensitive_post_parameters('api_key')
@api_view(['GET', 'POST'])
def configurations(request):
    try:
        require_operator(request.user)
        if request.method == 'POST':
            if isinstance(request.data, dict) and 'expected_revision' in request.data:
                return Response(initialize_chat_configuration(request.user, request.data), status=201)
            profile = create_configuration(request.user, request.data, from_workspace=True)
            return Response({'id': profile.pk, **{key: value for key, value
                in profile.configuration.items() if key != 'secret_ref'}}, status=201)
        purpose = request.query_params.get('purpose', 'chat')
        if purpose not in ACTIVE_PURPOSES:
            raise ValueError('Invalid model purpose')
        profiles = ModelConfiguration.objects.filter(purpose=purpose).only('purpose', 'configuration').order_by('-pk')
        effective = effective_embedding() if purpose == 'embedding' else None
        if effective and effective['managed']:
            # A legacy reader is not a switchable writer, even when its old profile is still stored.
            rows = []
        elif purpose == 'embedding':
            # The writer has its own revision and verification process. It is not a switchable model.
            # Hide its saved profile even if the deployment has removed its contract.
            writers = ModelBinding.objects.filter(purpose=EMBEDDING_WRITE_PURPOSE, profile_id__isnull=False)
            profiles = profiles.exclude(pk__in=writers.values('profile_id'))
            rows = list(islice((row for row in profiles.iterator(chunk_size=100)
                                if not _is_embedding_write_profile(row)), 100))
        else:
            rows = list(profiles[:100])
        result = {'purpose': purpose,
                         'current': {key: value for key, value in current_configuration(purpose).items()
                                     if key != 'secret_ref'},
                         'results': [{'id': row.pk, **{key: value for key, value
                             in row.configuration.items() if key != 'secret_ref'}} for row in rows],
                         'bindings': list(ModelBinding.objects.filter(purpose__in=ACTIVE_PURPOSES).values(
                             'purpose', 'profile_id', 'revision')),
                         'availability': list(ModelAvailability.objects.filter(profile_id__in=[row.pk for row in rows]).values(
                             'profile_id', 'is_open', 'revision', 'verified_at')),
                         'registered_models': registered_embedding_models() if effective and not effective['managed'] else [],
                         'activation_purposes': sorted(ACTIVE_PURPOSES)}
        if effective:
            result['effective_embedding'] = effective
        require_operator(request.user)
        return Response(result)
    except ManagedEmbedding:
        return Response({'code': 'embedding_managed'}, status=409)
    except PermissionError:
        return Response({'detail': 'Model configuration permission required'}, status=403)
    except (ValueError, TypeError, ModelConfiguration.DoesNotExist):
        return Response({'detail': 'Invalid model configuration'}, status=400)


@never_cache
@sensitive_post_parameters('api_key')
@api_view(['POST'])
def test_connection(request):
    try:
        require_operator(request.user)
        if isinstance(request.data, dict) and 'use_current' in request.data:
            if (set(request.data) != {'purpose', 'use_current'} or request.data['purpose'] != 'embedding'
                    or request.data['use_current'] is not True):
                raise ValueError('Invalid current model probe')
            try:
                label = probe_current_embedding(request.user)
            except ModelConfigurationChanged:
                return Response({'code': 'embedding_changed'}, status=409)
            except (ValueError, TypeError, KeyError, RuntimeError, TimeoutError, ModelConfiguration.DoesNotExist):
                return Response({'code': 'embedding_unavailable'}, status=503)
            return Response({'source': 'current_embedding', 'label': label})
        if (not isinstance(request.data, dict) or not {'endpoint', 'api_key'} <= set(request.data)
                or set(request.data) - {'endpoint', 'api_key', 'profile_id', 'purpose', 'model'}):
            raise ValueError('请填写 API 地址和 Key')
        purpose = request.data.get('purpose', 'chat')
        require_editable_purpose(purpose)
        requested_model = request.data.get('model')
        models = probe_models(request.data['endpoint'],
            request.data['api_key'] or (saved_api_key(request.data['profile_id'], request.data['endpoint'], purpose=purpose)
                if request.data.get('profile_id') else ''), purpose=purpose, model=requested_model)
        require_operator(request.user)
        registered = purpose == 'embedding' and any(
            requested_model == option['id'] or requested_model in option['models']
            for option in registered_embedding_models())
        return Response({'models': models,
                         'source': 'registered_artifact' if registered else 'remote_catalog'})
    except ManagedEmbedding:
        return Response({'code': 'embedding_managed'}, status=409)
    except PermissionError:
        return Response({'detail': 'Model configuration permission required'}, status=403)
    except (ValueError, TypeError, AttributeError, ModelConfiguration.DoesNotExist):
        return Response({'detail': '无法验证模型服务，请检查地址、API Key 和服务状态'}, status=400)


@never_cache
@api_view(['POST'])
def activate(request, pk):
    try:
        require_operator(request.user)
        if not isinstance(request.data, dict) or set(request.data) != {'expected_revision'}:
            return Response({'detail': 'Invalid activation request'}, status=400)
        binding = activate_configuration(request.user, pk, request.data['expected_revision'], from_workspace=True)
        return Response({'purpose': binding.purpose, 'profile_id': binding.profile_id, 'revision': binding.revision})
    except ManagedEmbedding:
        return Response({'code': 'embedding_managed'}, status=409)
    except PermissionError:
        return Response({'detail': 'Model configuration permission required'}, status=403)
    except ModelConfiguration.DoesNotExist:
        return Response({'detail': 'Model configuration not found'}, status=404)
    except (ValueError, TypeError) as error:
        return Response({'detail': str(error)}, status=409)


@never_cache
@api_view(['GET'])
def available_chat(request):
    from conversation.asset_access import current_session_matches
    if not getattr(request.user, 'is_authenticated', False) or not current_session_matches(request.user):
        return Response({'detail': 'Authentication required'}, status=401)
    if request.query_params:
        return Response({'detail': 'Invalid model directory request'}, status=400)
    rows = []
    for item in ModelAvailability.objects.filter(is_open=True, profile__purpose='chat').select_related('profile').order_by('profile_id')[:100]:
        try:
            select_chat_configuration({'profile_id': item.profile_id, 'revision': item.revision})
        except (ModelConfigurationChanged, ValueError, TypeError):
            continue
        rows.append({'id': item.profile_id, 'revision': item.revision,
                     'label': item.profile.label, 'model': item.profile.configuration['model']})
    if not current_session_matches(request.user):
        return Response({'detail': 'Authentication required'}, status=401)
    default = ModelBinding.objects.filter(purpose='chat').values_list('profile_id', flat=True).first()
    return Response({'results': rows, 'default_profile_id': default if any(row['id'] == default for row in rows) else None})


def _availability_change(request, pk, operation, **options):
    try:
        require_operator(request.user)
        if type(request.data) is not dict or set(request.data) != {'expected_revision'}:
            raise ValueError('Invalid model availability request')
        result = operation(request.user, pk, request.data['expected_revision'], **options)
        return Response({'profile_id': pk, 'revision': result.revision,
                         'is_open': result.is_open if isinstance(result, ModelAvailability) else False})
    except ManagedEmbedding:
        return Response({'code': 'embedding_managed'}, status=409)
    except PermissionError:
        return Response({'detail': 'Model configuration permission required'}, status=403)
    except ModelConfiguration.DoesNotExist:
        return Response({'detail': 'Model configuration not found'}, status=404)
    except (ValueError, TypeError):
        return Response({'detail': 'Model configuration changed or unavailable; refresh before retrying'}, status=409)


@never_cache
@api_view(['POST'])
def open_model(request, pk):
    return _availability_change(request, pk, open_configuration)


@never_cache
@api_view(['POST'])
def disable_model(request, pk):
    return _availability_change(request, pk, disable_configuration, from_workspace=True)
