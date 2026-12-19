"""Read-only aggregation of recorded recovery evidence; never authorises traffic."""
from django.db import transaction

from knowledge_bases.models import KnowledgeBase
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from .recovery_execution import _offline, execution_observation, locked_execution
from .recovery_objects import recovery_object_inventory


@transaction.atomic
def recovery_execution_readiness(actor, library_id, execution_id):
    """Inspect current local records without mistaking them for release proof.

    Existing byte receipts describe an earlier read, not current filesystem
    integrity. All release requirements below remain unverified even when
    both bounded journals and all recorded object checks are complete.
    """
    _offline()
    if type(library_id) is not int or library_id < 1:
        raise ValueError('Invalid recovery readiness scope')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    plan = observation[0]
    inventory = recovery_object_inventory(actor, library_id, execution.pk)
    counts, outcomes = inventory['counts'], inventory['recorded_outcomes']
    checks = {
        'frozen_restriction_cursors_covered': execution.state == 'cursors_covered',
        'object_inventory_matches_manifest': not any(counts[name] for name in (
            'unlisted_versions', 'manifest_hash_mismatches', 'deleted_versions_still_visible',
            'manifest_objects_without_database_version')),
        'object_checks_recorded': not (outcomes['blocked'] or outcomes['unverified']),
    }
    # Long inventory scans must not preserve stale operator or scope truth.
    _offline()
    recovery_operator(actor)
    library.refresh_from_db()
    current = locked_execution(library, execution.pk)
    if library.policy_version != policy_version or execution_observation(current) != observation:
        raise Conflict('Recovery evidence changed during readiness inspection')
    return {
        'execution_id': str(execution.pk), 'plan_sha256': plan['plan_sha256'],
        'policy_version': policy_version, 'local_checks': checks,
        'local_records_covered': all(checks.values()), 'object_inventory': inventory,
        'byte_checks_are_point_in_time': True, 'release_ready': False, 'traffic_permitted': False,
        'unverified_requirements': [
            'old_primary_fencing', 'common_recovery_watermark', 'other_authorization_deltas',
            'current_object_byte_reverification', 'content_review_and_deletion',
            'index_graph_rebuild', 'task_execution_delivery_reconciliation', 'full_recovery_approval',
        ],
    }
