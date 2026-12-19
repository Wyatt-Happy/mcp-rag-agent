"""Frozen local execution ownership and observed direct-child exit receipts.

Only the reviewed synthetic driver below exists today. It never reads training
text or produces weights. Production remains disabled until a real driver and
its deployment isolation have been validated. A receipt proves a supervised
direct child was reaped and its temporary workspace removed; it proves neither
GPU release nor cessation of arbitrary descendants, remote jobs or copies.
"""
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from documents.storage import object_root
from identity.models import IdentityState, ManagedLocalIdentity, ServiceAccount
from identity.services import authorize_service_account
from ingestion.sandbox import SandboxCommandResult, run_bounded_command
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import visible_to
from operations.recovery_gate import recovery_locked
from .dataset import dataset_fingerprint
from .models import TrainingDataset, TrainingExecution, TrainingExecutionEvent, TrainingExitReceipt, TrainingRun
from .services import ReviewConflict, _check_training_dataset_current


_RUNNER_ID = 'local-synthetic-v1'
_SYNTHETIC_PROGRAM = '''import json, os, time
from pathlib import Path
request = json.loads(Path(os.environ["MCP_RAG_SANDBOX_INPUT"]).read_text(encoding="utf-8"))
output = Path(os.environ["MCP_RAG_SANDBOX_OUTPUT"])
(output / "synthetic-output.txt").write_text("synthetic execution only", encoding="utf-8")
print(json.dumps({"execution_id": request["execution_id"], "runner_id": "local-synthetic-v1"}), flush=True)
time.sleep(request["delay_seconds"])
'''


def _runner():
    # An environment setting cannot select an executable, command or URL.
    # The only opt-in is a code-reviewed, non-training local test driver.
    if not settings.LOCAL_MODE or getattr(settings, 'MCP_RAG_TRAINING_LOCAL_EXECUTION_ENABLED', False) is not True:
        raise ReviewConflict('Training execution runner is not available')
    timeout = getattr(settings, 'MCP_RAG_TRAINING_EXECUTION_TIMEOUT_SECONDS', 5)
    delay = getattr(settings, 'MCP_RAG_TRAINING_LOCAL_DELAY_SECONDS', 0)
    if type(timeout) is not int or not 1 <= timeout <= 60 or type(delay) is not int or not 0 <= delay <= 30:
        raise ValueError('Invalid reviewed training execution limits')
    return {'id': _RUNNER_ID, 'sha256': hashlib.sha256(_SYNTHETIC_PROGRAM.encode()).hexdigest(),
            'python_version': list(sys.version_info[:3]), 'timeout_seconds': timeout, 'delay_seconds': delay}


def _execution_id(value):
    try:
        parsed = UUID(str(value))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError('Invalid training execution identity') from error
    if str(parsed) != str(value):
        raise ValueError('Invalid training execution identity')
    return parsed


def _actor(actor, *, revision=None):
    user = get_user_model().objects.select_for_update().filter(pk=getattr(actor, 'pk', None), is_active=True).first()
    if user is None:
        raise PermissionError('Training operator is not available')
    identity = IdentityState.objects.select_for_update().filter(user=user).first()
    if identity is None:
        raise PermissionError('Training operator identity truth is unavailable')
    expected = revision if revision is not None else getattr(actor, '_identity_revision', identity.revision)
    if type(expected) is not int or identity.revision != expected:
        raise PermissionError('Training operator identity changed')
    user._identity_revision = expected
    if hasattr(actor, '_mfa_revision'):
        user._mfa_revision = actor._mfa_revision
    return user, identity


def _locked_run(run_id):
    if type(run_id) is not int or run_id < 1:
        raise ValueError('Invalid training run')
    library_id = TrainingRun.objects.filter(pk=run_id).values_list('dataset__knowledge_base_id', flat=True).first()
    if library_id is None:
        raise TrainingRun.DoesNotExist
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    run = TrainingRun.objects.select_for_update(of=('self',)).select_related('dataset').get(pk=run_id)
    dataset = TrainingDataset.objects.select_for_update().get(pk=run.dataset_id)
    if dataset.knowledge_base_id != library.pk:
        raise ReviewConflict('Training scope changed')
    run.dataset = dataset
    return run, library


def _machine(account_id, credential_revision, library_id):
    if type(account_id) is not int or account_id < 1 or type(credential_revision) is not int or credential_revision < 1:
        raise PermissionError('Training machine identity is required')
    ServiceAccount.objects.select_for_update().filter(pk=account_id).first()
    return authorize_service_account(account_id, credential_revision=credential_revision,
                                     scope=f'reviews.training:{library_id}')


def _run_identity(run):
    return dataset_fingerprint([run.pk, run.dataset_id, run.created_at.isoformat(), run.adapter_name,
                                run.base_model, run.method, run.dataset_fingerprint, run.dataset_policy_version])


def _snapshot(run, actor, machine, runner):
    dataset = run.dataset
    _check_training_dataset_current(dataset)
    if (run.content_retired_at is not None or run.dataset_fingerprint != dataset.dataset_fingerprint
            or run.dataset_policy_version != dataset.policy_version
            or dataset_fingerprint(dataset.manifest) != dataset.dataset_fingerprint):
        raise ReviewConflict('Training snapshot is no longer valid')
    sources = list(dataset.samples.select_related('source_version').order_by('pk')[:1001])
    if not sources or len(sources) > 1000:
        raise ReviewConflict('Local training execution sample budget exceeded')
    if any(sample.source_sha256 != sample.source_version.sha256 for sample in sources):
        raise ReviewConflict('Training source identity changed')
    factor = ManagedLocalIdentity.objects.filter(user=actor).values_list('revision', flat=True).first()
    return {'runner': runner, 'run_identity_sha256': _run_identity(run),
            'config_sha256': dataset_fingerprint(run.config), 'dataset_id': dataset.pk,
            'dataset_sha256': dataset.dataset_fingerprint, 'policy_version': dataset.policy_version,
            'sources_sha256': dataset_fingerprint([[sample.pk, sample.source_version_id, sample.source_sha256,
                sample.content_sha256, sample.authorization_policy_version] for sample in sources]),
            'actor_sha256': dataset_fingerprint([actor.pk, actor.username, actor.date_joined.isoformat(),
                                                  actor._identity_revision, factor]),
            'mfa_revision': factor, 'machine_sha256': dataset_fingerprint([machine.pk, machine.name,
                                                  machine.revision, machine.credential_revision])}


def _event(execution, action, *, actor=None):
    return TrainingExecutionEvent.objects.create(execution=execution, action=action,
        actor=actor or execution.actor, snapshot_sha256=execution.snapshot_sha256)


@transaction.atomic
def begin_training_execution(actor, run_id, *, service_account_id, credential_revision):
    runner = _runner()
    user, identity = _actor(actor)
    run, library = _locked_run(run_id)
    if recovery_locked() or not visible_to(user, 'manage').filter(pk=library.pk).exists():
        raise PermissionError('Training execution is not permitted')
    machine = _machine(service_account_id, credential_revision, library.pk)
    snapshot = _snapshot(run, user, machine, runner)
    fingerprint = dataset_fingerprint(snapshot)
    prior = TrainingExecution.objects.select_for_update().filter(run=run).first()
    if prior is not None:
        if (prior.actor_id != user.pk or prior.service_account_id != machine.pk
                or prior.identity_revision != identity.revision or prior.machine_revision != machine.revision
                or prior.credential_revision != credential_revision or prior.snapshot != snapshot
                or prior.snapshot_sha256 != fingerprint):
            raise ReviewConflict('Training execution ownership changed')
        return prior
    if (run.status != TrainingRun.Status.QUEUED or run.started_at is not None or run.completed_at is not None
            or run.artifact_ref or run.artifact_sha256 or run.metrics or run.error_code):
        raise ReviewConflict('Training run has already been executed')
    execution = TrainingExecution.objects.create(run=run, actor=user, identity_revision=identity.revision,
        service_account=machine, machine_revision=machine.revision, credential_revision=credential_revision,
        runner_id=_RUNNER_ID, snapshot=snapshot, snapshot_sha256=fingerprint)
    _event(execution, 'claimed')
    return execution


def _owned(execution, actor, service_account_id, credential_revision, run, library):
    user, _ = _actor(actor, revision=execution.identity_revision)
    if (execution.runner_id != _RUNNER_ID or execution.actor_id != user.pk or execution.service_account_id != service_account_id
            or execution.credential_revision != credential_revision
            or dataset_fingerprint(execution.snapshot) != execution.snapshot_sha256):
        raise ReviewConflict('Training execution ownership changed')
    factor = execution.snapshot.get('mfa_revision')
    if factor is not None:
        user._mfa_revision = factor
    machine = _machine(service_account_id, credential_revision, library.pk)
    if (machine.revision != execution.machine_revision or recovery_locked()
            or not visible_to(user, 'manage').filter(pk=library.pk).exists()
            or _snapshot(run, user, machine, _runner()) != execution.snapshot):
        raise ReviewConflict('Training execution authorization or snapshot changed')
    return user


@transaction.atomic
def _activate(actor, run_id, execution_id, service_account_id, credential_revision):
    # Human first, matching the deletion/identity lock order, then library/run.
    _actor(actor)
    run, library = _locked_run(run_id)
    execution = TrainingExecution.objects.select_for_update().get(pk=_execution_id(execution_id), run=run)
    user = _owned(execution, actor, service_account_id, credential_revision, run, library)
    if execution.state == 'exited':
        if training_exit_proof(run.pk) is None:
            raise ReviewConflict('Training exit evidence changed')
        return execution, False
    if execution.state != 'claimed' or execution.cancel_requested_at is not None or run.status != TrainingRun.Status.QUEUED:
        raise ReviewConflict('Training execution cannot be started again')
    started = timezone.now()
    execution.state, execution.started_at = 'running', started
    execution.save(update_fields=['state', 'started_at'])
    run.status, run.started_at = TrainingRun.Status.RUNNING, started
    run.save(update_fields=['status', 'started_at'])
    _event(execution, 'started', actor=user)
    return execution, True


@transaction.atomic
def _permitted(execution_id):
    candidate = TrainingExecution.objects.get(pk=execution_id)
    user, _ = _actor(candidate.actor, revision=candidate.identity_revision)
    run, library = _locked_run(candidate.run_id)
    execution = TrainingExecution.objects.select_for_update().get(pk=execution_id)
    if (execution.state != 'running' or execution.cancel_requested_at is not None
            or run.status != TrainingRun.Status.RUNNING or run.started_at != execution.started_at):
        return False
    _owned(execution, user, execution.service_account_id, execution.credential_revision, run, library)
    return True


@transaction.atomic
def cancel_training_execution(actor, execution_id):
    user, _ = _actor(actor)
    candidate = TrainingExecution.objects.get(pk=_execution_id(execution_id))
    run, library = _locked_run(candidate.run_id)
    if not visible_to(user, 'manage').filter(pk=library.pk).exists():
        raise PermissionError('Training cancellation is not permitted')
    execution = TrainingExecution.objects.select_for_update().get(pk=candidate.pk)
    if execution.state not in {'claimed', 'running'} or execution.cancel_requested_at is not None:
        return execution
    execution.cancel_requested_at = timezone.now()
    if execution.state == 'claimed':
        execution.state = 'cancelled'
        if run.content_retired_at is None:
            run.status, run.error_code, run.completed_at = TrainingRun.Status.CANCELLED, 'training_cancelled', timezone.now()
            run.save(update_fields=['status', 'error_code', 'completed_at'])
    execution.save(update_fields=['cancel_requested_at', 'state'])
    _event(execution, 'cancel_requested', actor=user)
    return execution


def _receipt_payload(execution, *, returncode, outcome, stdout_sha256, stderr_sha256, exited_at):
    return {'execution_id': str(execution.pk), 'run_id': execution.run_id,
            'snapshot_sha256': execution.snapshot_sha256, 'boundary': 'direct_child', 'returncode': returncode,
            'outcome': outcome, 'stdout_sha256': stdout_sha256, 'stderr_sha256': stderr_sha256,
            'workspace_removed': True, 'exited_at': exited_at.isoformat()}


def _native_exit_code(value):
    # Python exposes negative POSIX signal codes and unsigned Windows DWORD
    # statuses. Preserve those exact facts; a signed SQL int32 is too small.
    if type(value) is not int or not -(2**31) <= value <= 2**32 - 1:
        raise ValueError('Invalid supervised child exit code')
    return value


@transaction.atomic
def _finish(execution_id, result, *, child_observed):
    candidate = TrainingExecution.objects.get(pk=execution_id)
    # Recording the observed exit must also work after operator/machine
    # revocation; it cannot revive access or accept the child's stale result.
    get_user_model().objects.select_for_update().get(pk=candidate.actor_id)
    run, library = _locked_run(candidate.run_id)
    execution = TrainingExecution.objects.select_for_update().get(pk=execution_id)
    if execution.state != 'running' or run.started_at != execution.started_at:
        raise ReviewConflict('Training supervisor ownership changed')
    if not child_observed:
        # Keep started_at: supervisor ownership was activated, but no child
        # was observed. This must not manufacture an unstarted-run proof.
        execution.state = 'unknown'
        execution.save(update_fields=['state'])
        _event(execution, 'not_started')
        if run.content_retired_at is None and run.status == TrainingRun.Status.RUNNING:
            run.status, run.error_code, run.completed_at = TrainingRun.Status.CANCELLED, 'training_not_started', timezone.now()
            run.save(update_fields=['status', 'error_code', 'completed_at'])
        return execution
    try:
        current = _permitted(execution.pk)
    except Exception:
        current = False
    if result.cancelled:
        outcome = 'cancelled'
    elif result.timed_out:
        outcome = 'timed_out'
    elif result.output_limited:
        outcome = 'output_limited'
    elif not current:
        outcome = 'stale'
    elif result.returncode != 0:
        outcome = 'failed'
    else:
        try:
            valid = json.loads(result.stdout) == {'execution_id': str(execution.pk), 'runner_id': _RUNNER_ID}
        except (ValueError, TypeError):
            valid = False
        outcome = 'synthetic_completed' if valid else 'failed'
    exited_at = timezone.now()
    payload = _receipt_payload(execution, returncode=result.returncode, outcome=outcome,
        stdout_sha256=hashlib.sha256(result.stdout.encode()).hexdigest(),
        stderr_sha256=hashlib.sha256(result.stderr.encode()).hexdigest(), exited_at=exited_at)
    TrainingExitReceipt.objects.create(execution=execution, snapshot_sha256=execution.snapshot_sha256,
        returncode=result.returncode, outcome=outcome, stdout_sha256=payload['stdout_sha256'],
        stderr_sha256=payload['stderr_sha256'], exited_at=exited_at, receipt_sha256=dataset_fingerprint(payload))
    execution.state = 'exited'
    execution.save(update_fields=['state'])
    _event(execution, 'exited')
    if run.content_retired_at is None and run.status == TrainingRun.Status.RUNNING:
        # The driver produces no weights; a zero child exit is not successful
        # training. It cannot satisfy the existing adapter publish gate.
        run.status = TrainingRun.Status.CANCELLED if outcome in {'cancelled', 'stale'} else TrainingRun.Status.FAILED
        run.error_code = 'synthetic_execution_only' if outcome == 'synthetic_completed' else f'training_{outcome}'
        run.completed_at = exited_at
        run.save(update_fields=['status', 'error_code', 'completed_at'])
    return execution


@transaction.atomic
def _supervision_unknown(execution_id):
    candidate = TrainingExecution.objects.get(pk=execution_id)
    get_user_model().objects.select_for_update().get(pk=candidate.actor_id)
    run, _ = _locked_run(candidate.run_id)
    execution = TrainingExecution.objects.select_for_update().get(pk=execution_id)
    if execution.state == 'running':
        execution.state = 'unknown'
        execution.save(update_fields=['state'])
        _event(execution, 'supervision_unknown')
        if run.content_retired_at is None and run.status == TrainingRun.Status.RUNNING:
            run.status, run.error_code, run.completed_at = TrainingRun.Status.FAILED, 'training_exit_unknown', timezone.now()
            run.save(update_fields=['status', 'error_code', 'completed_at'])


def execute_training_execution(actor, run_id, execution_id, *, service_account_id, credential_revision):
    """Consume a matching claim once; duplicate/old messages never relaunch it."""
    execution, launch = _activate(actor, run_id, execution_id, service_account_id, credential_revision)
    if not launch:
        return execution
    preflight = []

    def allowed():
        try:
            permitted = _permitted(execution.pk) is True
        except Exception:
            permitted = False
        if not preflight:
            preflight.append(permitted)
        return permitted

    try:
        # Only digests/IDs enter the local synthetic child, never dataset
        # text, prompts, arbitrary user configuration or service credentials.
        with tempfile.TemporaryDirectory(prefix='training-execution-', dir=object_root()) as workspace:
            root = Path(workspace)
            input_path = root / 'request.json'
            output_dir = root / 'output'
            output_dir.mkdir()
            input_path.write_text(json.dumps({'execution_id': str(execution.pk),
                'delay_seconds': execution.snapshot['runner']['delay_seconds']}), encoding='utf-8')
            result = run_bounded_command([sys.executable, '-I', '-c', _SYNTHETIC_PROGRAM],
                input_path=input_path, output_dir=output_dir, allowed=allowed,
                limits={'output_bytes': 4096}, timeout_seconds=execution.snapshot['runner']['timeout_seconds'])
            if not isinstance(result, SandboxCommandResult):
                raise ValueError('Invalid supervisor result')
            _native_exit_code(result.returncode)
        # TemporaryDirectory cleanup has completed before any exit receipt.
    except Exception:
        _supervision_unknown(execution.pk)
        raise ReviewConflict('Training child exit or workspace cleanup was not verified') from None
    return _finish(execution.pk, result, child_observed=bool(preflight and preflight[0]))


def training_exit_proof(run_id):
    """Return checked process evidence only; it never authorizes asset deletion."""
    execution = TrainingExecution.objects.select_related('run__dataset').filter(run_id=run_id, state='exited').first()
    if execution is None:
        return None
    receipt = TrainingExitReceipt.objects.filter(execution=execution).first()
    if receipt is not None:
        try:
            _native_exit_code(receipt.returncode)
        except ValueError:
            return None
    run = execution.run
    if (receipt is None or execution.runner_id != _RUNNER_ID
            or dataset_fingerprint(execution.snapshot) != execution.snapshot_sha256
            or execution.snapshot.get('run_identity_sha256') != _run_identity(run)
            or execution.snapshot.get('dataset_id') != run.dataset_id
            or execution.snapshot.get('dataset_sha256') != run.dataset.dataset_fingerprint
            or receipt.snapshot_sha256 != execution.snapshot_sha256 or receipt.boundary != 'direct_child'
            or not receipt.workspace_removed or execution.started_at is None
            or receipt.exited_at < execution.started_at or run.started_at != execution.started_at
            or run.status in {'queued', 'running'} or run.artifact_ref or run.artifact_sha256
            or not execution.events.filter(action='exited', actor_id=execution.actor_id,
                                           snapshot_sha256=execution.snapshot_sha256).exists()):
        return None
    payload = _receipt_payload(execution, returncode=receipt.returncode, outcome=receipt.outcome,
        stdout_sha256=receipt.stdout_sha256, stderr_sha256=receipt.stderr_sha256, exited_at=receipt.exited_at)
    if dataset_fingerprint(payload) != receipt.receipt_sha256:
        return None
    return {'execution_id': str(execution.pk), 'receipt_id': receipt.pk,
            'receipt_sha256': receipt.receipt_sha256, 'snapshot_sha256': execution.snapshot_sha256,
            'boundary': receipt.boundary, 'workspace_removed': True, 'real_training': False}
