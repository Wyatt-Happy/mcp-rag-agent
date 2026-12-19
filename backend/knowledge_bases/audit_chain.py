"""本地授权审计哈希链。

The chain is an application-level tamper-evidence check.  It does not replace
WORM storage or an external audit anchor, but it makes accidental/bulk edits
to authorization history detectable before a local report or recovery replay
uses that history.
"""

import hashlib
import json
import logging
from datetime import timezone as datetime_timezone

from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone


CHAIN_VERSION = 'authorization-audit-v1'


class AuthorizationAuditIntegrityError(RuntimeError):
    """The governance transaction failed; deployment isolation is unconfirmed."""


def _payload(*, scope, scope_id, actor_id, subject_id, policy_version, action,
             details, previous_digest, created_at):
    return {
        'chain_version': CHAIN_VERSION,
        'scope': scope,
        'scope_id': scope_id,
        'actor_id': actor_id,
        'subject_id': subject_id,
        'policy_version': policy_version,
        'action': action,
        'details': details,
        'previous_digest': previous_digest,
        'created_at': created_at.isoformat(),
    }


def event_digest(**payload):
    encoded = json.dumps(payload, cls=DjangoJSONEncoder, ensure_ascii=False,
                         sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def prepare_event(instance, *, scope_field, scope, using='default'):
    """Fill the immutable timestamp and chain fields before an audit insert."""
    if not instance.created_at:
        instance.created_at = timezone.now()
    if timezone.is_naive(instance.created_at):
        raise ValueError('Authorization audit timestamp must be timezone-aware')
    # PostgreSQL returns timestamptz in UTC. Canonicalize before hashing so
    # caller offsets and database round trips cannot change the signed text.
    instance.created_at = instance.created_at.astimezone(datetime_timezone.utc)
    scope_id = getattr(instance, f'{scope_field}_id')
    resource_model = instance._meta.get_field(scope_field).remote_field.model
    resource = resource_model.objects.using(using).select_for_update().get(pk=scope_id)
    previous = type(instance).objects.using(using).filter(**{f'{scope_field}_id': scope_id}).order_by(
        '-policy_version', '-pk').first()
    if type(instance.policy_version) is not int or instance.policy_version < 1:
        raise ValueError('Invalid authorization audit version')
    if previous is not None or resource.audit_start_version:
        # full chain scan under the existing scope lock; replace with
        # verified external anchor prefixes when durable sealing is integrated.
        events = type(instance).objects.using(using).filter(
            **{f'{scope_field}_id': scope_id}).order_by('policy_version', 'pk')
        if not _verify_events(events, scope=scope, scope_id=scope_id,
                              start_version=resource.audit_start_version,
                              end_version=instance.policy_version - 1):
            from operations.authorization_gate import latch_anchor_fault
            latch_anchor_fault()
            logging.getLogger(__name__).critical(
                'authorization_audit_integrity_failed scope=%s scope_id=%s '
                'actor_id=%s policy_version=%s isolation_confirmed=false',
                scope, scope_id, instance.actor_id, instance.policy_version)
            raise AuthorizationAuditIntegrityError('Authorization audit integrity check failed')
    if resource.audit_start_version == 0:
        resource_model.objects.using(using).filter(pk=scope_id).update(
            audit_start_version=instance.policy_version)
    previous_digest = previous.event_digest if previous else ''
    instance.previous_digest = previous_digest
    instance.event_digest = event_digest(**_payload(
        scope=scope, scope_id=scope_id, actor_id=instance.actor_id,
        subject_id=instance.subject_id, policy_version=instance.policy_version,
        action=instance.action, details=instance.details,
        previous_digest=previous_digest, created_at=instance.created_at,
    ))


def finalize_event(instance, *, scope):
    """Verify the inserted row without any UPDATE permission on history."""
    stored = type(instance).objects.using(instance._state.db).get(pk=instance.pk)
    expected = event_digest(**_payload(
        scope=scope, scope_id=instance.__dict__[f'{scope}_id'],
        actor_id=instance.actor_id, subject_id=instance.subject_id,
        policy_version=instance.policy_version, action=instance.action,
        details=instance.details, previous_digest=instance.previous_digest,
        created_at=instance.created_at,
    ))
    actual = event_digest(**_payload(
        scope=scope, scope_id=stored.__dict__[f'{scope}_id'],
        actor_id=stored.actor_id, subject_id=stored.subject_id,
        policy_version=stored.policy_version, action=stored.action,
        details=stored.details, previous_digest=stored.previous_digest,
        created_at=stored.created_at,
    ))
    if expected != instance.event_digest or actual != expected or stored.event_digest != expected:
        from operations.authorization_gate import latch_anchor_fault
        latch_anchor_fault()
        raise AuthorizationAuditIntegrityError('Authorization audit insert integrity check failed')
    from .installation_scope import consume_installation_audit
    if consume_installation_audit(stored, scope=scope):
        return
    from operations.authorization_gate import require_audit_event_anchor
    require_audit_event_anchor(instance, scope)
    from .provisioning import finalize_scope_creation
    finalize_scope_creation(instance, scope)


def _verify_events(events, *, scope, scope_id, start_version, end_version):
    """Verify the exact persisted prefix before reading or extending a chain."""
    if start_version < 1 or end_version < start_version:
        return False
    expected_previous = ''
    expected_version = start_version
    found = False
    for event in events.iterator():
        if (event.policy_version != expected_version
                or event.previous_digest != expected_previous):
            return False
        expected = event_digest(**_payload(
            scope=scope, scope_id=scope_id, actor_id=event.actor_id,
            subject_id=event.subject_id, policy_version=event.policy_version,
            action=event.action, details=event.details,
            previous_digest=event.previous_digest, created_at=event.created_at,
        ))
        if event.event_digest != expected:
            return False
        expected_previous = event.event_digest
        expected_version += 1
        found = True
    return found and expected_version - 1 == end_version


def verify_chain(model, *, scope_field, scope, scope_id):
    """Return False for gaps, reordered events, or changed payload/digests."""
    if type(scope_id) is not int or scope_id < 1:
        return False
    resource_model = model._meta.get_field(scope_field).remote_field.model
    resource = resource_model.objects.filter(pk=scope_id).first()
    if resource is None or resource.audit_start_version < 1:
        return False
    events = model.objects.filter(**{f'{scope_field}_id': scope_id}).order_by(
        'policy_version', 'pk')
    return (_verify_events(events, scope=scope, scope_id=scope_id,
                          start_version=resource.audit_start_version,
                          end_version=resource.policy_version)
            and resource_model.objects.filter(pk=scope_id,
                policy_version=resource.policy_version,
                audit_start_version=resource.audit_start_version).exists())


def verify_authorization_audit_chain(scope, scope_id):
    """Verify one organization, project, or knowledge-base audit stream."""
    from .models import AccessChange, OrganizationAccessChange, ProjectAccessChange

    models = {
        'organization': (OrganizationAccessChange, 'organization'),
        'project': (ProjectAccessChange, 'project'),
        'knowledge_base': (AccessChange, 'knowledge_base'),
    }
    target = models.get(scope)
    if target is None:
        return False
    model, scope_field = target
    return verify_chain(model, scope_field=scope_field, scope=scope, scope_id=scope_id)
