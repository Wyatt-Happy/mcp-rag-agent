"""First web installation: the first visitor of a genuinely empty instance creates the admin.

There is no deployer token. Whoever submits first on an uninitialized instance
becomes the single administrator; the singleton binding and one transaction
make every later or concurrent submit fail. Open /startup right after deploying.
"""
from datetime import timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from operations.recovery_gate import recovery_locked
from .administration import current_administrator
from .installation import InstallationError, _schema_ready, initialize_installation
from .models import AdministratorBinding


def _business_assets_present():
    # Fail closed for any persisted business/control data. Only migration/auth
    # framework metadata and an empty default system group are installation data.
    for label in ('identity', 'knowledge_bases', 'documents', 'ingestion', 'retrieval',
                  'knowledge_graph', 'conversation', 'agents', 'reviews', 'model_gateway', 'operations'):
        if label == 'knowledge_graph' and not apps.is_installed(label):
            continue
        for model in apps.get_app_config(label).get_models():
            query = model.objects.all()
            if model._meta.label_lower == 'documents.workspacegroup':
                groups = list(query.values('is_system', 'creator_id', 'active', 'sharing_clearance', 'name', 'revision')[:2])
                # New installs create no group; an older empty default group (now retired) is still
                # installation data, active or not.
                if len(groups) > 1 or any(not row['is_system'] or row['creator_id'] is not None
                                        or row['sharing_clearance'] != 0
                                        or row['name'] != '工作区' or row['revision'] != 1 for row in groups):
                    return True
            elif model._meta.label_lower == 'agents.businessskill':
                # agents.0009 seeds this disabled, unpublished draft on every
                # genuinely empty migration. Any edit/addition is business data.
                query = query.exclude(initialization_key='basic-comparison-v1', created_by__isnull=True,
                    name='基础资料比较', task_kind='compare', enabled=False, revision=1, published_version__isnull=True,
                    draft_text='先核对资料版本及适用条件，再逐项对照受权证据。保留原有数值、单位和引文；列出差异、资料缺口以及需要人工确认的事项。证据不足时明确说明，不推断未提供的事实。')
                if query.exists():
                    return True
            elif query.exists():
                return True
    return False


def installation_status():
    binding = AdministratorBinding.objects.select_related('user').filter(pk=1).first()
    if binding is not None:
        return 'initialized' if current_administrator(binding.user) is not None else 'recovery_required'
    if get_user_model().objects.exists() or _business_assets_present():
        return 'recovery_required'
    return 'uninitialized'


def _require_empty():
    if recovery_locked():
        raise InstallationError('recovery_in_progress')
    if installation_status() != 'uninitialized':
        raise InstallationError('installation_not_empty')


@sensitive_variables()
def initialize_web_installation(*, username, password, confirm_password):
    try:
        with transaction.atomic():
            _require_empty()
            now = timezone.now()
            result = initialize_installation(mode='new', expected_revision=0,
                expires_at=now + timedelta(days=90), review_due_at=now + timedelta(days=90),
                reason='First web installation of an empty instance', username=username,
                password=password, confirm_password=confirm_password)
            from knowledge_bases.installation_scope import prepare_installation_workspace
            prepare_installation_workspace(user_id=result['user_id'],
                identity_revision=result['identity_revision'], managed_revision=result['managed_revision'],
                binding_revision=result['binding_revision'])
            if recovery_locked():
                raise InstallationError('recovery_in_progress')
    except IntegrityError:
        raise InstallationError('installation_conflicted') from None
    except OperationalError as error:
        code = getattr(error.__cause__, 'sqlite_errorcode', None)
        if type(code) is int and code & 255 in {5, 6}:
            raise InstallationError('installation_conflicted') from None
        raise
