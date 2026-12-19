"""Explicit database-bound deployment continuation for a scopeless installation."""
import hashlib
import json
from pathlib import Path

from django.conf import settings
from django.db import transaction

from identity.installation import InstallationError, _schema_ready
from knowledge_bases.installation_scope import (_locked_administrator, _require_scopeless,
    INSTALLATION_LIBRARY_NAME, INSTALLATION_ORGANIZATION_NAME, INSTALLATION_PROJECT_NAME,
    prepare_installation_workspace)
from .workspace_resources import workspace_capacity_configuration


def installation_database_fingerprint():
    config = settings.DATABASES['default']
    name = str(config['NAME'])
    if config['ENGINE'] == 'django.db.backends.sqlite3':
        name = str(Path(name).resolve())
    identity = {'alias': 'default', 'engine': config['ENGINE'], 'name': name,
                'host': str(config.get('HOST', '')), 'port': str(config.get('PORT', ''))}
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def _admit(parameters):
    if (not isinstance(parameters['target_database_sha256'], str)
            or parameters['target_database_sha256'] != installation_database_fingerprint()):
        raise InstallationError('workspace_database_target_changed')
    return _locked_administrator(parameters['user_id'], parameters['identity_revision'],
        parameters['managed_revision'], parameters['binding_revision'])


def preflight_workspace_installation(*, target_database_sha256, user_id,
                                    identity_revision, managed_revision, binding_revision):
    _schema_ready()
    parameters = locals().copy()
    with transaction.atomic():
        _admit(parameters)
        _require_scopeless()
        return {'status': 'plan_only', 'database_sha256': target_database_sha256,
            'administrator_id': user_id, 'identity_revision': identity_revision,
            'managed_revision': managed_revision, 'binding_revision': binding_revision,
            'organization_name': INSTALLATION_ORGANIZATION_NAME,
            'project_name': INSTALLATION_PROJECT_NAME, 'knowledge_base_name': INSTALLATION_LIBRARY_NAME,
            'capacity': workspace_capacity_configuration(), 'authorization_trust': 'pending', 'writes': 0}


def continue_workspace_installation(**parameters):
    preflight_workspace_installation(**parameters)
    with transaction.atomic():
        _admit(parameters)
        result = prepare_installation_workspace(**{key: value for key, value in parameters.items()
                                                   if key != 'target_database_sha256'})
        _admit(parameters)
        return result
