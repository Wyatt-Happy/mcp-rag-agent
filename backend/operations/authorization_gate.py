"""Signed-anchor gates for business writes and export delivery.

Trust files and the irreversible sequence floor belong to independent deployment
operations. This module only reads them; its process latch is not site fencing.
"""
import json
import logging
from pathlib import Path
from threading import Lock

from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils import timezone

from knowledge_bases.models import KnowledgeBase, Organization, Project
from .authorization_anchor import (
    AnchorGenerationAdvanced, AnchorVerificationError, _IDENTITY_FIELDS,
    _check_sequences, _sequence_snapshot, _unique_pairs, _utc, _verify_anchor_snapshot,
)


_FAULT_LOCK = Lock()
_FAULTED = False
_STALE_SCOPES = set()


class AuthorizationAnchorGateError(RuntimeError):
    """The protected action was refused, without claiming deployment isolation."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def anchor_gate_enabled():
    # Only explicitly local operation can disable the gate.
    return (not getattr(settings, 'LOCAL_MODE', False)
            or getattr(settings, 'MCP_RAG_AUTHORIZATION_ANCHOR_GATE', False))


def latch_anchor_fault():
    global _FAULTED
    if anchor_gate_enabled():
        with _FAULT_LOCK:
            _FAULTED = True
        logging.getLogger(__name__).critical(
            'authorization_anchor_manual_recovery_required isolation_confirmed=false')


def _read_bounded(path, limit):
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise AuthorizationAnchorGateError('authorization_anchor_unavailable')
    try:
        with Path(path).open('rb') as source:
            data = source.read(limit + 1)
    except (OSError, ValueError):
        raise AuthorizationAnchorGateError('authorization_anchor_unavailable') from None
    if not data or len(data) > limit:
        raise AuthorizationAnchorGateError('authorization_anchor_unavailable')
    return data


def _trust_entries(raw):
    try:
        trust = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs)
        if (not isinstance(trust, dict) or set(trust) != {'format_version', 'scopes'}
                or type(trust['format_version']) is not int or trust['format_version'] != 1
                or not isinstance(trust['scopes'], list) or len(trust['scopes']) > 10000):
            raise ValueError
        entries = {}
        for entry in trust['scopes']:
            if (not isinstance(entry, dict) or set(entry) != {
                    'expected', 'minimum_sequence', 'anchor_file', 'public_key_file'}
                    or not isinstance(entry['expected'], dict)
                    or set(entry['expected']) != _IDENTITY_FIELDS):
                raise ValueError
            expected = entry['expected']
            if (expected['scope'] not in {'organization', 'project', 'knowledge_base'}
                    or type(expected['scope_id']) is not int or expected['scope_id'] < 1
                    or type(entry['minimum_sequence']) is not int or entry['minimum_sequence'] < 1):
                raise ValueError
            identity = (expected['scope'], expected['scope_id'])
            if identity in entries:
                raise ValueError
            entries[identity] = entry
        return entries
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise AnchorVerificationError('anchor_trust_configuration_invalid') from None


def _locked_scopes(scope, scope_id):
    """NOWAIT avoids inversion with callers already holding child resource locks."""
    if scope == 'knowledge_base':
        library = KnowledgeBase.objects.select_for_update(nowait=True).get(pk=scope_id)
        project = Project.objects.select_for_update(nowait=True).get(pk=library.project_id)
        organization = Organization.objects.select_for_update(nowait=True).get(pk=project.organization_id)
        return [('organization', organization.pk), ('project', project.pk), ('knowledge_base', library.pk)]
    if scope == 'project':
        project = Project.objects.select_for_update(nowait=True).get(pk=scope_id)
        organization = Organization.objects.select_for_update(nowait=True).get(pk=project.organization_id)
        return [('organization', organization.pk), ('project', project.pk)]
    if scope == 'organization':
        organization = Organization.objects.select_for_update(nowait=True).get(pk=scope_id)
        return [('organization', organization.pk)]
    raise AnchorVerificationError('anchor_scope_unavailable')


def _verify_trust_generation(trust_path, scopes):
    """Pin a whole trust document; one legal advance can retry the whole group."""
    for attempt in range(2):
        # Capture before opening trust, so an already-lower stable document is
        # a real replay, while a higher reader after this pin is only a race.
        observation = _sequence_snapshot()
        raw_trust = _read_bounded(trust_path, 1024 * 1024)
        entries = _trust_entries(raw_trust)
        snapshots = []
        advanced = False
        for identity in scopes:
            entry = entries.get(identity)
            if entry is None:
                raise AuthorizationAnchorGateError('authorization_anchor_unavailable')
            try:
                report = _verify_anchor_snapshot(
                    _read_bounded(entry['anchor_file'], 65536),
                    _read_bounded(entry['public_key_file'], 8192),
                    expected=entry['expected'], minimum_sequence=entry['minimum_sequence'],
                    max_age_seconds=getattr(settings, 'MCP_RAG_AUTHORIZATION_ANCHOR_MAX_AGE', 900),
                    nowait=True, _sequence_observation=observation)
            except AnchorGenerationAdvanced as error:
                # The verifier raises only after this pinned prefix was fully
                # checked. Do not skip a later scope's signature/prefix errors.
                if error.report is None:
                    raise AnchorVerificationError('anchor_inspection_incomplete') from None
                report = error.report
                advanced = True
            snapshots.append((entry['expected'], report))
        trust_changed = _read_bounded(trust_path, 1024 * 1024) != raw_trust
        try:
            _check_sequences(((expected, report['seal_sequence'], report['anchor_sha256'])
                              for expected, report in snapshots), observation)
        except AnchorGenerationAdvanced:
            advanced = True
        if advanced or trust_changed:
            if attempt:
                raise AuthorizationAnchorGateError('authorization_anchor_unavailable') from None
            continue
        return snapshots
    raise AuthorizationAnchorGateError('authorization_anchor_unavailable')


@transaction.atomic
def require_authorization_anchor(scope, scope_id, *, allow_stale=False, using='default'):
    """Check every enclosing scope inside the caller's transaction, with no cache."""
    if not anchor_gate_enabled():
        return
    with _FAULT_LOCK:
        if _FAULTED:
            raise AuthorizationAnchorGateError('authorization_anchor_manual_recovery_required')
    if using != 'default':
        raise AuthorizationAnchorGateError('authorization_anchor_unavailable')
    try:
        trust_path = getattr(settings, 'MCP_RAG_AUTHORIZATION_ANCHOR_TRUST_FILE', '')
        snapshots = _verify_trust_generation(trust_path, _locked_scopes(scope, scope_id))
        stale = False
        with _FAULT_LOCK:
            if _FAULTED:
                raise AuthorizationAnchorGateError('authorization_anchor_manual_recovery_required')
            for expected, report in snapshots:
                identity = (expected['scope'], expected['scope_id'])
                if (timezone.now() - _utc(report['verified_through_at'])).total_seconds() > report['max_age_seconds']:
                    _STALE_SCOPES.add(identity)
                    stale = True
                elif identity in _STALE_SCOPES:
                    _STALE_SCOPES.remove(identity)
                    logging.getLogger(__name__).info(
                        'authorization_anchor_fresh_again scope=%s scope_id=%s', *identity)
        if stale and not allow_stale:
            raise AuthorizationAnchorGateError('authorization_anchor_stale')
    except AnchorVerificationError as error:
        if str(error) in {'anchor_inspection_incomplete', 'anchor_snapshot_changed_or_incomplete'}:
            raise AuthorizationAnchorGateError('authorization_anchor_unavailable') from None
        latch_anchor_fault()
        raise AuthorizationAnchorGateError('authorization_anchor_manual_recovery_required') from None
    except (DatabaseError, KnowledgeBase.DoesNotExist, Project.DoesNotExist, Organization.DoesNotExist):
        raise AuthorizationAnchorGateError('authorization_anchor_unavailable') from None


def require_audit_event_anchor(instance, scope):
    """Unknown and mixed governance actions default to requiring a fresh anchor."""
    action = instance.action
    if action == 'project_membership':
        action = instance.details.get('action')
    restrictive = action in {
        'deny', 'revoke', 'action_revoke', 'scoped_revoke', 'member_deny', 'member_revoke',
        'request_reject', 'recovery_hold', 'recovery_replay',
    }
    if action == 'organization_membership':
        restrictive = instance.details.get('denied') is True
    if action == 'library_governance':
        before, after = instance.details.get('before'), instance.details.get('after')
        restrictive = (
            isinstance(before, dict) and isinstance(after, dict)
            and set(before) == set(after) == {'name', 'security_level', 'published', 'access_scope'}
            and type(before['security_level']) is int and type(after['security_level']) is int
            and 0 <= before['security_level'] <= after['security_level'] <= 3
            and type(before['published']) is bool and type(after['published']) is bool
            and (before['published'] or not after['published'])
            and (before['access_scope'] == after['access_scope'] or after['access_scope'] == 'restricted'))
    require_authorization_anchor(scope, getattr(instance, scope + '_id'),
        allow_stale=restrictive, using=instance._state.db)
