"""双人限域应急控制身份；权限只与既有operate授权取交集。"""
from datetime import timedelta
import hashlib
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, F, Func, JSONField, OuterRef, Q
from django.db.models.functions import Now
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import (BreakGlassAccount, BreakGlassApproval, BreakGlassEvent, BreakGlassRequest,
                     IdentityChange, IdentityState, ManagedLocalIdentity, UserDeletion)


BREAK_GLASS_MAX_LIFETIME = timedelta(minutes=30)


def break_glass_subject_accounts(user_id):
    # The registration event preserves the original restricted subject even
    # if somebody changes the mutable account relation outside the service.
    # Literal IDs are adapted by JSONField's lookup. PostgreSQL expression
    # bindings (the RLS subject) must likewise become a JSON numeric value;
    # bigint = jsonb is invalid and casting JSON text would change semantics.
    json_subject = (Func(user_id, function='pg_catalog.to_jsonb', output_field=JSONField())
                    if hasattr(user_id, 'resolve_expression') else user_id)
    return BreakGlassAccount.objects.filter(
        Q(subject_id=user_id)
        | Q(events__action='registered', events__details__subject_id=json_subject)).distinct()


def _human(actor):
    return isinstance(actor, get_user_model()) and actor.pk is not None


def _reason(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise ValueError('Invalid emergency reason')
    return value.strip()


def _managed_material(user, at):
    return ManagedLocalIdentity.objects.filter(user=user, active=True, responsible__is_active=True,
                                               expires_at__gt=at, review_due_at__gt=at).first()


def _operator(actor, permission=None, *, revision=None, factor=None):
    if not _human(actor):
        raise PermissionError('Emergency human identity required')
    user = get_user_model().objects.filter(pk=actor.pk, is_active=True).first()
    revision = getattr(actor, '_identity_revision', None) if revision is None else revision
    factor = getattr(actor, '_mfa_revision', None) if factor is None else factor
    material = _managed_material(user, timezone.now()) if user else None
    if (user is None or type(revision) is not int or type(factor) is not int
            or material is None or material.revision != factor
            or not IdentityState.objects.filter(user=user, revision=revision).exists()
            or break_glass_subject_accounts(user.pk).exists()
            or permission and not user.has_perm(permission)):
        raise PermissionError('Emergency operator is unavailable')
    user._identity_revision = revision
    user._mfa_revision = factor
    return user


def _scope(actor, library_id):
    from knowledge_bases.services import visible_to
    if not visible_to(actor, 'operate').filter(pk=library_id).exists():
        raise PermissionError('Emergency control scope is unavailable')


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def _event_payload(event):
    return {'account_id': event.account_id, 'request_id': event.request_id, 'actor_id': event.actor_id,
            'sequence': event.sequence, 'action': event.action, 'details': event.details,
            'previous_digest': event.previous_digest, 'created_at': event.created_at.isoformat()}


def _append_event(account, actor, action, details, request=None):
    # Callers serialize on the account row; no independently mutable audit tail.
    previous = account.events.order_by('-sequence').first() if account else None
    event = BreakGlassEvent(account=account, request=request,
        actor=actor if _human(actor) else None,
        sequence=account.audit_sequence + 1 if account else 0, action=action, details=details,
        previous_digest=previous.event_digest if previous else '', created_at=timezone.now())
    event.event_digest = _digest(_event_payload(event))
    event.save()
    if account:
        account.audit_sequence = event.sequence
        account.save(update_fields=['audit_sequence'])
    return event


def verify_break_glass_events(account_id):
    account = BreakGlassAccount.objects.filter(pk=account_id).first()
    if account is None:
        return False
    return _valid_events(account, list(account.events.order_by('sequence')))


def _valid_events(account, events):
    previous = ''
    sequence = 0
    for event in events:
        sequence += 1
        if (event.sequence != sequence or event.previous_digest != previous
                or event.event_digest != _digest(_event_payload(event))):
            return False
        previous = event.event_digest
    return sequence > 0 and sequence == account.audit_sequence


def _same_details(details, expected):
    if not isinstance(details, dict) or set(details) != set(expected):
        return False
    for field, value in expected.items():
        actual = details[field]
        if type(actual) is not type(value):
            return False
        if field in {'created_at', 'expires_at'}:
            try:
                parsed = parse_datetime(actual)
                if parsed is None or not timezone.is_aware(parsed) or parsed != parse_datetime(value):
                    return False
            except (ValueError, TypeError):
                return False
        elif actual != value:
            return False
    return True


def _registration_matches(account, events):
    registered = [event for event in events if event.action == 'registered']
    if len(registered) != 1:
        return False
    event = registered[0]
    details = event.details
    return (event.sequence == 1 and event.request_id is None
        and event.actor_id == account.registered_by_id and isinstance(details, dict)
        and type(details.get('subject_id')) is int and details['subject_id'] == account.subject_id
        and details.get('custodian_ids') == [account.custodian_one_id, account.custodian_two_id]
        and isinstance(details.get('custodian_ids'), list)
        and all(type(value) is int for value in details['custodian_ids'])
        and isinstance(details.get('reason'), str) and bool(details['reason'].strip()))


def _registered_account(account):
    events = list(account.events.order_by('sequence'))
    return _valid_events(account, events) and _registration_matches(account, events)


def _request_details(request, *, subject_revision=None):
    return {'subject_id': request.account.subject_id, 'reason': request.reason, 'action': request.action,
        'knowledge_base_id': request.knowledge_base_id, 'expires_at': request.expires_at.isoformat(),
        'created_at': request.created_at.isoformat(), 'requested_by_id': request.requested_by_id,
        'subject_identity_revision': request.subject_identity_revision if subject_revision is None else subject_revision,
        'subject_mfa_revision': request.subject_mfa_revision,
        'requester_identity_revision': request.requester_identity_revision,
        'requester_mfa_revision': request.requester_mfa_revision, 'policy_version': request.policy_version}


def _approval_details(approval, request):
    return {'approval_id': approval.pk, 'actor_id': approval.actor_id,
        'knowledge_base_id': request.knowledge_base_id, 'action': request.action,
        'identity_revision': approval.identity_revision, 'mfa_revision': approval.mfa_revision,
        'created_at': approval.created_at.isoformat()}


def _bound_proof(request, *, active):
    account = request.account
    events = list(account.events.order_by('sequence'))
    if not _valid_events(account, events) or not _registration_matches(account, events):
        raise PermissionError('Emergency registration proof changed')
    scoped = [event for event in events if event.request_id == request.pk]
    requested = [event for event in scoped if event.action == 'requested']
    activated = [event for event in scoped if event.action == 'activated']
    expected_revision = request.subject_identity_revision - (1 if active else 0)
    if (len(requested) != 1 or requested[0].actor_id != request.requested_by_id
            or not _same_details(requested[0].details,
                                 _request_details(request, subject_revision=expected_revision))
            or len(activated) != (1 if active else 0)):
        raise PermissionError('Emergency request proof changed')
    approval_events = [event for event in scoped if event.action == 'approved']
    approvals = list(request.approvals.select_related('actor'))
    if len(approval_events) != len(approvals):
        raise PermissionError('Emergency approval proof is unavailable')
    for approval in approvals:
        recorded = [event for event in approval_events if event.actor_id == approval.actor_id]
        if (len(recorded) != 1 or recorded[0].sequence <= requested[0].sequence
                or not _same_details(recorded[0].details, _approval_details(approval, request))):
            raise PermissionError('Emergency approval proof changed')
    if active and (activated[0].actor_id not in {account.custodian_one_id, account.custodian_two_id}
            or not _same_details(activated[0].details, _request_details(request))
            or any(event.sequence >= activated[0].sequence for event in approval_events)):
        raise PermissionError('Emergency activation proof changed')
    # Freeze the few records that confer authority into lazy authorization SQL.
    return [events[0], *requested, *approval_events, *activated], approvals


def _denial(actor, operation, *, account_id=None, request_id=None):
    with transaction.atomic():
        request_id = request_id if type(request_id) is int and request_id > 0 else None
        account_id = account_id if type(account_id) is int and account_id > 0 else None
        request = BreakGlassRequest.objects.filter(pk=request_id).first() if request_id else None
        account_id = request.account_id if request else account_id
        account = BreakGlassAccount.objects.select_for_update().filter(pk=account_id).first()
        _append_event(account, actor, 'denied', {'operation': operation}, request)


def _lock_account(account_id, *, additional_actor_ids=()):
    # Match identity lifecycle's user-first lock order, then serialize proofs.
    account = BreakGlassAccount.objects.filter(pk=account_id).first()
    if account is None:
        raise PermissionError('Emergency account is unavailable')
    requester_ids = account.requests.filter(status__in=['pending', 'active']).values_list('requested_by_id', flat=True)
    user_ids = {account.subject_id, account.custodian_one_id, account.custodian_two_id,
                account.registered_by_id, *requester_ids, *additional_actor_ids}
    user_ids.update(event.details.get('subject_id') for event in account.events.filter(action='registered')
                    if isinstance(event.details, dict) and type(event.details.get('subject_id')) is int)
    list(get_user_model().objects.select_for_update().filter(pk__in=user_ids).order_by('pk'))
    return BreakGlassAccount.objects.select_for_update().get(pk=account.pk)


def _request(request_id):
    if type(request_id) is not int or request_id < 1:
        raise ValueError('Invalid emergency request')
    request = BreakGlassRequest.objects.filter(pk=request_id).first()
    if request is None:
        raise PermissionError('Emergency request is unavailable')
    return request


def _set_subject(account, active, actor, reason, *, subject_id=None):
    subject = get_user_model().objects.select_for_update().get(pk=subject_id or account.subject_id)
    if active and UserDeletion.objects.filter(user=subject).exists():
        raise PermissionError('Application deleted identity cannot be reactivated')
    state = IdentityState.objects.select_for_update().filter(user=subject).first()
    if active and state is None:
        raise PermissionError('Emergency identity truth is unavailable')
    subject.is_active = active
    subject.save(update_fields=['is_active'])
    # Missing identity truth is never recreated. Narrowing still disables the
    # subject; the independent emergency freeze event records that decision.
    if state is None:
        return None
    state.revision += 1
    state.save(update_fields=['revision'])
    IdentityChange.objects.create(actor=actor or account.registered_by, subject=subject,
        revision=state.revision, active=active, source='break_glass', reason=reason)
    return state.revision


def _freeze(account, request, reason, actor=None):
    if request and request.status == 'frozen':
        return
    used = bool(request and request.status == 'active')
    subject_ids = {account.subject_id}
    subject_ids.update(event.details.get('subject_id') for event in account.events.filter(action='registered')
                       if isinstance(event.details, dict) and type(event.details.get('subject_id')) is int)
    for subject in get_user_model().objects.filter(pk__in=subject_ids).order_by('pk'):
        if subject.is_active or used:
            _set_subject(account, False, actor, reason, subject_id=subject.pk)
    if request:
        request.status = 'frozen'
        request.frozen_at = timezone.now()
        request.save(update_fields=['status', 'frozen_at'])
    if used:
        account.review_required = True
        account.save(update_fields=['review_required'])
    _append_event(account, actor, 'frozen', {'reason': reason}, request)


def freeze_break_glass(subject_id, *, reason):
    reason = _reason(reason)
    with transaction.atomic():
        found = break_glass_subject_accounts(subject_id).first()
        if found is None:
            return
        account = _lock_account(found.pk)
        request = account.requests.select_for_update().filter(status__in=['pending', 'active']).first()
        if request or get_user_model().objects.filter(pk=subject_id, is_active=True).exists():
            _freeze(account, request, reason)


def register_break_glass(actor, *, subject_id, custodian_ids, expected_revision, reason):
    try:
        reason = _reason(reason)
        if (type(subject_id) is not int or subject_id < 1 or type(expected_revision) is not int
                or expected_revision < 1 or not isinstance(custodian_ids, (list, tuple))
                or len(custodian_ids) != 2 or any(type(value) is not int or value < 1 for value in custodian_ids)
                or len({subject_id, *custodian_ids}) != 3):
            raise ValueError('Invalid emergency preregistration')
        with transaction.atomic():
            list(get_user_model().objects.select_for_update().filter(
                pk__in={subject_id, *custodian_ids, getattr(actor, 'pk', None)}).order_by('pk'))
            operator = _operator(actor, 'identity.manage_breakglassaccount')
            subject = get_user_model().objects.filter(pk=subject_id, is_active=True).first()
            material = _managed_material(subject, timezone.now()) if subject else None
            if (subject is None or subject.pk == operator.pk or subject.is_superuser or subject.is_staff
                    or subject.groups.exists() or subject.user_permissions.exists() or material is None
                    or break_glass_subject_accounts(subject.pk).exists()):
                raise PermissionError('Emergency subject is unavailable')
            for custodian_id in custodian_ids:
                custodian = get_user_model().objects.filter(pk=custodian_id, is_active=True).first()
                if (custodian is None or _managed_material(custodian, timezone.now()) is None
                        or not custodian.has_perm('identity.approve_breakglassrequest')
                        or break_glass_subject_accounts(custodian.pk).exists()):
                    raise PermissionError('Emergency custodian is unavailable')
            state = IdentityState.objects.select_for_update().filter(user=subject).first()
            if state is None or state.revision != expected_revision:
                raise ValueError('Emergency identity revision changed')
            account = BreakGlassAccount.objects.create(subject=subject, custodian_one_id=custodian_ids[0],
                custodian_two_id=custodian_ids[1], registered_by=operator)
            _set_subject(account, False, operator, reason)
            _append_event(account, operator, 'registered', {'reason': reason,
                'custodian_ids': list(custodian_ids), 'subject_id': subject_id})
            return account
    except (PermissionError, ValueError):
        _denial(actor, 'register')
        raise


def request_break_glass(actor, account_id, *, knowledge_base_id, action, expires_at, reason):
    try:
        reason = _reason(reason)
        now = timezone.now()
        if (type(account_id) is not int or account_id < 1 or type(knowledge_base_id) is not int
                or knowledge_base_id < 1 or action != 'control_status'
                or not isinstance(expires_at, timezone.datetime) or not timezone.is_aware(expires_at)
                or not now < expires_at <= now + BREAK_GLASS_MAX_LIFETIME):
            raise ValueError('Invalid emergency scope or expiry')
        with transaction.atomic():
            account = _lock_account(account_id, additional_actor_ids=(getattr(actor, 'pk', None),))
            operator = _operator(actor, 'identity.manage_breakglassaccount')
            if operator.pk in {account.subject_id, account.custodian_one_id, account.custodian_two_id}:
                raise PermissionError('Emergency requester must be independent')
            from knowledge_bases.models import KnowledgeBase
            library = KnowledgeBase.objects.select_for_update().filter(pk=knowledge_base_id).first()
            if library is None:
                raise PermissionError('Emergency control scope is unavailable')
            _scope(operator, library.pk)
            if account.review_required or not _registered_account(account):
                raise PermissionError('Emergency review is required')
            if account.requests.filter(status__in=['pending', 'active']).exists():
                raise ValueError('An emergency request already exists')
            subject = get_user_model().objects.get(pk=account.subject_id)
            material = _managed_material(subject, now)
            state = IdentityState.objects.filter(user=subject).first()
            if subject.is_active or material is None or state is None:
                raise PermissionError('Emergency subject is unavailable')
            request = BreakGlassRequest.objects.create(account=account, knowledge_base=library,
                requested_by=operator, action=action, reason=reason, expires_at=expires_at,
                subject_identity_revision=state.revision,
                subject_mfa_revision=material.revision, requester_identity_revision=operator._identity_revision,
                requester_mfa_revision=operator._mfa_revision, policy_version=library.policy_version)
            _append_event(account, operator, 'requested', _request_details(request), request)
            return request
    except (PermissionError, ValueError):
        _denial(actor, 'request', account_id=account_id)
        raise


def _current_request(request, *, active):
    now = timezone.now()
    account = request.account
    subject = get_user_model().objects.get(pk=account.subject_id)
    material = _managed_material(subject, now)
    from operations.recovery_gate import recovery_locked
    proof_events, approvals = _bound_proof(request, active=active)
    if (request.status != ('active' if active else 'pending') or account.review_required
            or request.expires_at <= now or request.expires_at > request.created_at + BREAK_GLASS_MAX_LIFETIME
            or request.action != 'control_status' or recovery_locked()
            or material is None or material.revision != request.subject_mfa_revision
            or subject.is_active != active or subject.is_superuser or subject.is_staff
            or subject.groups.exists() or subject.user_permissions.exists()
            or not IdentityState.objects.filter(user=subject, revision=request.subject_identity_revision).exists()
            or request.knowledge_base.policy_version != request.policy_version):
        raise PermissionError('Emergency proof is unavailable')
    requester = _operator(request.requested_by, 'identity.manage_breakglassaccount',
        revision=request.requester_identity_revision, factor=request.requester_mfa_revision)
    if requester.pk in {account.subject_id, account.custodian_one_id, account.custodian_two_id}:
        raise PermissionError('Emergency requester must be independent')
    _scope(requester, request.knowledge_base_id)
    for approval in approvals:
        if approval.actor_id not in {account.custodian_one_id, account.custodian_two_id}:
            raise PermissionError('Emergency approval identity changed')
        custodian = _operator(approval.actor, 'identity.approve_breakglassrequest',
            revision=approval.identity_revision, factor=approval.mfa_revision)
        _scope(custodian, request.knowledge_base_id)
    if active and len(approvals) != 2:
        raise PermissionError('Two emergency approvals are required')
    return proof_events, approvals


def approve_break_glass(actor, request_id, *, otp):
    try:
        with transaction.atomic():
            found = _request(request_id)
            account = _lock_account(found.account_id,
                                    additional_actor_ids=(found.requested_by_id, getattr(actor, 'pk', None)))
            request = BreakGlassRequest.objects.select_for_update().select_related(
                'account', 'knowledge_base', 'requested_by').get(pk=request_id)
            operator = _operator(actor, 'identity.approve_breakglassrequest')
            if (operator.pk not in {account.custodian_one_id, account.custodian_two_id}
                    or operator.pk == request.requested_by_id):
                raise PermissionError('Emergency approval must be independent')
            _current_request(request, active=request.status == 'active')
            _scope(operator, request.knowledge_base_id)
            if request.approvals.filter(actor=operator).exists():
                return request
            from .mfa import authenticate_second_factor
            proof = authenticate_second_factor(operator, otp)
            if proof == (operator.pk, operator._mfa_revision):
                approval = BreakGlassApproval.objects.create(request=request, actor=operator,
                    identity_revision=operator._identity_revision, mfa_revision=operator._mfa_revision)
                _append_event(account, operator, 'approved', _approval_details(approval, request), request)
                if request.approvals.count() == 2:
                    request.subject_identity_revision = _set_subject(account, True, operator, request.reason)
                    request.status = 'active'
                    request.save(update_fields=['subject_identity_revision', 'status'])
                    subject = get_user_model().objects.get(pk=account.subject_id)
                    subject._identity_revision = request.subject_identity_revision
                    subject._mfa_revision = request.subject_mfa_revision
                    _append_event(account, operator, 'activated', _request_details(request), request)
                    _scope(subject, request.knowledge_base_id)
                return request
        # Commit factor failure counters before reporting denial, so repeated
        # approval attempts cannot roll back the existing MFA rate limit.
        raise PermissionError('Fresh emergency factor is required')
    except (PermissionError, ValueError):
        _denial(actor, 'approve', request_id=request_id)
        raise


def _active_requests(user_id):
    requests = BreakGlassRequest.objects.filter(account__subject_id=user_id, status='active',
        action='control_status', account__review_required=False, expires_at__gt=Now(),
        account__subject__is_active=True, account__subject__is_superuser=False,
        account__subject__is_staff=False, account__subject__groups__isnull=True,
        account__subject__user_permissions__isnull=True,
        subject_identity_revision=F('account__subject__identitystate__revision'),
        subject_mfa_revision=F('account__subject__managedlocalidentity__revision'),
        policy_version=F('knowledge_base__policy_version'),
        requester_identity_revision=F('requested_by__identitystate__revision'),
        requester_mfa_revision=F('requested_by__managedlocalidentity__revision'),
        requested_by__is_active=True, requested_by__managedlocalidentity__active=True,
        requested_by__managedlocalidentity__responsible__is_active=True,
        requested_by__managedlocalidentity__expires_at__gt=Now(),
        requested_by__managedlocalidentity__review_due_at__gt=Now())
    approvals = BreakGlassApproval.objects.filter(request_id=OuterRef('pk'), actor__is_active=True,
        identity_revision=F('actor__identitystate__revision'), mfa_revision=F('actor__managedlocalidentity__revision'),
        actor__managedlocalidentity__active=True, actor__managedlocalidentity__responsible__is_active=True,
        actor__managedlocalidentity__expires_at__gt=Now(), actor__managedlocalidentity__review_due_at__gt=Now())
    return requests.filter(Exists(approvals.filter(actor_id=F('request__account__custodian_one_id'))),
                           Exists(approvals.filter(actor_id=F('request__account__custodian_two_id'))))


def guard_break_glass_scope(queryset, user, action):
    account = break_glass_subject_accounts(getattr(user, 'pk', None)).first()
    if account is None:
        return queryset
    if action != 'operate' or settings.MCP_RAG_RECOVERY_LOCK:
        return queryset.none()
    request = _active_requests(user.pk).select_related('account', 'knowledge_base', 'requested_by').first()
    if request is None:
        return queryset.none()
    try:
        proof_events, approvals = _current_request(request, active=True)
    except PermissionError:
        return queryset.none()
    account = request.account
    current = _active_requests(user.pk).filter(pk=request.pk,
        account_id=account.pk, account__subject_id=account.subject_id,
        account__custodian_one_id=account.custodian_one_id, account__custodian_two_id=account.custodian_two_id,
        account__registered_by_id=account.registered_by_id, account__audit_sequence=account.audit_sequence,
        knowledge_base_id=request.knowledge_base_id, requested_by_id=request.requested_by_id,
        action=request.action, reason=request.reason, expires_at=request.expires_at, created_at=request.created_at,
        subject_identity_revision=request.subject_identity_revision, subject_mfa_revision=request.subject_mfa_revision,
        requester_identity_revision=request.requester_identity_revision,
        requester_mfa_revision=request.requester_mfa_revision, policy_version=request.policy_version)
    for event in proof_events:
        current = current.filter(Exists(BreakGlassEvent.objects.filter(pk=event.pk,
            account_id=event.account_id, request_id=event.request_id, actor_id=event.actor_id,
            sequence=event.sequence, action=event.action, details=event.details,
            event_digest=event.event_digest, previous_digest=event.previous_digest, created_at=event.created_at)))
    for approval in approvals:
        current = current.filter(Exists(BreakGlassApproval.objects.filter(pk=approval.pk,
            request_id=approval.request_id, actor_id=approval.actor_id,
            identity_revision=approval.identity_revision, mfa_revision=approval.mfa_revision,
            created_at=approval.created_at)))
    from knowledge_bases.services import visible_to
    for approval in approvals:
        custodian = approval.actor
        custodian._identity_revision = approval.identity_revision
        custodian._mfa_revision = approval.mfa_revision
        queryset = queryset.filter(pk__in=visible_to(custodian, 'operate').values('pk'))
    requester = request.requested_by
    requester._identity_revision = request.requester_identity_revision
    requester._mfa_revision = request.requester_mfa_revision
    return queryset.filter(Exists(current.filter(knowledge_base_id=OuterRef('pk'))),
        pk=request.knowledge_base_id,
        pk__in=visible_to(requester, 'operate').values('pk'))


def break_glass_identity_allowed(user_id):
    account = break_glass_subject_accounts(user_id).first()
    if account is None:
        return True
    request = account.requests.select_related('account', 'knowledge_base', 'requested_by').filter(status='active').first()
    try:
        if request is None:
            raise PermissionError('No active emergency proof')
        _current_request(request, active=True)
        subject = get_user_model().objects.get(pk=user_id)
        subject._identity_revision = request.subject_identity_revision
        subject._mfa_revision = request.subject_mfa_revision
        _scope(subject, request.knowledge_base_id)
        return True
    except PermissionError:
        freeze_break_glass(user_id, reason='emergency_proof_expired_or_revoked')
        return False


def inspect_break_glass_control(actor, request_id):
    try:
        with transaction.atomic():
            found = _request(request_id)
            account = _lock_account(found.account_id,
                                    additional_actor_ids=(found.requested_by_id, getattr(actor, 'pk', None)))
            request = BreakGlassRequest.objects.select_for_update().select_related(
                'account', 'knowledge_base', 'requested_by').get(pk=request_id)
            if not _human(actor) or actor.pk != account.subject_id:
                raise PermissionError('Emergency control identity is unavailable')
            _current_request(request, active=True)
            if (getattr(actor, '_identity_revision', None) != request.subject_identity_revision
                    or getattr(actor, '_mfa_revision', None) != request.subject_mfa_revision):
                raise PermissionError('Emergency control session changed')
            _scope(actor, request.knowledge_base_id)
            library = request.knowledge_base
            result = {'knowledge_base_id': library.pk, 'policy_version': library.policy_version,
                'recovery_authorization_pending': library.recovery_authorization_pending,
                'recovery_content_pending': library.recovery_content_pending}
            _append_event(account, actor, 'used', {'action': request.action,
                'knowledge_base_id': library.pk, 'policy_version': library.policy_version}, request)
            _freeze(account, request, 'control_operation_completed', actor)
            return result
    except (PermissionError, ValueError):
        _denial(actor, 'control', request_id=request_id)
        if _human(actor):
            freeze_break_glass(actor.pk, reason='control_scope_or_proof_denied')
        raise


def review_break_glass(actor, account_id, *, reason):
    try:
        reason = _reason(reason)
        with transaction.atomic():
            account = _lock_account(account_id)
            operator = _operator(actor, 'identity.manage_breakglassaccount')
            if account.requests.filter(status__in=['pending', 'active']).exists():
                raise PermissionError('Emergency account remains in use')
            if not _registered_account(account):
                raise PermissionError('Emergency audit proof is unavailable')
            account.review_required = False
            account.save(update_fields=['review_required'])
            _append_event(account, operator, 'reviewed', {'reason': reason})
            return account
    except (PermissionError, ValueError):
        _denial(actor, 'review', account_id=account_id)
        raise


def restrict_break_glass_http(request):
    if not break_glass_subject_accounts(request.user.pk).exists():
        return None
    active = _active_requests(request.user.pk).first()
    allowed = {'/api/identity/me/', '/api/identity/logout/'}
    if active:
        allowed.add(f'/api/identity/break-glass/requests/{active.pk}/control/')
    if request.path_info in allowed:
        return None
    _denial(request.user, 'http_scope', request_id=active.pk if active else None)
    freeze_break_glass(request.user.pk, reason='http_scope_denied')
    from django.http import JsonResponse
    response = JsonResponse({'detail': 'Emergency control scope denied'}, status=403)
    response['Cache-Control'] = 'no-store'
    return response
