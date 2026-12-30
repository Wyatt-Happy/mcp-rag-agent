"""A reusable original needs a sealed owner/run binding and fresh source checks."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass
from ipaddress import ip_address
import logging
import re
from urllib.parse import urlsplit

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, connection, transaction

from .evidence_identity import evidence_identity
from .evidence_prompt import project_prompt
from .models import ConversationRun, EvidenceReceipt
from .replay import _authorized_snapshot, _digest


_binding = ContextVar('evidence_receipt_binding', default=None)
_unavailable = (PermissionError, ObjectDoesNotExist, DatabaseError, ValueError, LookupError,
                TypeError, AttributeError, OverflowError, RecursionError)
logger = logging.getLogger(__name__)


def _key(value):
    return type(value) is int and value > 0


@contextmanager
def receipt_scope(owner_id, run_id):
    """Temporarily narrow this transaction to exactly one owner's one receipt."""
    if not _key(owner_id) or not _key(run_id):
        raise PermissionError('Invalid evidence identity')
    with transaction.atomic():
        if connection.vendor != 'postgresql':
            yield
            return
        # A nested atomic() commits a savepoint, not the outer transaction.
        # Restore any prior settings even on such a successful nested call.
        # On failure atomic() rolls back both settings with the savepoint.
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('mra.receipt_owner', true), "
                           "current_setting('mra.receipt_run', true)")
            previous = tuple(value or '' for value in cursor.fetchone())
            keys = (str(owner_id), str(run_id))
            if any(previous) and (previous != keys or _binding.get() != (connection.connection, keys)):
                raise PermissionError('Unexpected receipt binding')
            bind = ("SELECT set_config('mra.receipt_owner', %s, true), "
                    "set_config('mra.receipt_run', %s, true)")
            cursor.execute(bind, keys)
            token = _binding.set((connection.connection, keys))
            try:
                yield
                if not connection.needs_rollback:
                    cursor.execute(bind, previous)
            finally:
                _binding.reset(token)


def read_receipt(owner_id, run_id):
    """A digest alone is never authorization to reuse a previous response."""
    with receipt_scope(owner_id, run_id):
        digest = EvidenceReceipt.objects.filter(
            owner_id=owner_id, run_id=run_id, run__conversation__owner_id=owner_id,
            run__conversation__deleted_at__isnull=True, run__content_retired_at__isnull=True,
            run__status='completed', run__replay_record__isnull=False,
        ).values_list('digest', flat=True).first()
    return digest if digest and re.fullmatch('[a-f0-9]{64}', digest) else None


def _check(valid):
    if not valid:
        raise PermissionError('Unavailable evidence receipt')


def local_model(client):
    from model_gateway.gateway import HTTPModelClient
    return isinstance(client, HTTPModelClient) and local_endpoint(client.endpoint)


def local_endpoint(endpoint):
    try:
        return ip_address(urlsplit(endpoint).hostname).is_loopback
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True)
class _Capture:
    owner: int
    run: int
    generation: int
    identity: str


def capture_identity(user, run, chunks):
    """Capture at selection, never reconstruct an absent receipt after completion."""
    if run.status != 'running' or not chunks:
        return None
    try:
        return _Capture(user.pk, run.pk, run.concurrency_generation, evidence_identity(user, run, chunks))
    except _unavailable as exc:
        logger.debug('evidence_capture_skipped run=%s reason=%s', run.pk, type(exc).__name__)
        return None


def _bound_digest(owner_id, run, seal, identity):
    _check(run.status == seal.manifest['status'] == 'completed' and run.pk == seal.run_id
           and run.content_retired_at is None and run.conversation.owner_id == owner_id
           and run.conversation.deleted_at is None and run.answer and run.citations
           and seal.sha256 == _digest([seal.manifest, seal.sources, seal.limitations])
           and _digest(run.question) == seal.manifest['query_fingerprint']
           and _digest(run.answer) == seal.manifest['output_fingerprint'])
    displayed = [{k: v for k, v in c.items() if k != 'task_id'} for c in run.citations]
    _check(list(run.messages.filter(role='assistant').values_list('content', 'citations'))
           == [(run.answer, displayed)])
    _check([{'candidate_id': c['chunk_id'], 'locator_fingerprint': _digest(c['locator'])}
            for c in displayed] == seal.manifest['citations'])
    return _digest(['originals/v1', owner_id, run.conversation_id, run.pk, run.concurrency_generation,
                    seal.sha256, run.citations, identity])


def _check_set(run, seal, rows):
    from .services import _citation
    by_reference = {row.evidence_reference: row for row in rows}
    proofs = {s['chunk_id']: s['retrieval'] for s in seal.sources if 'retrieval' in s}
    _check(len(by_reference) == len(proofs) == len(rows) == len(seal.manifest['candidates'])
           and len({s['chunk_id'] for s in seal.sources}) == len(seal.sources)
           and {s['candidate_id'] for s in seal.manifest['candidates']} == by_reference.keys()
           and all(row.replay_index == proofs[row.pk] for row in rows))
    _check(len({c['chunk_id'] for c in run.citations}) == len(run.citations))
    for citation in run.citations:
        row = by_reference[citation['chunk_id']]
        _check(all(citation.get(k) == v for k, v in _citation(row).items()))


def store_receipt(user, current, seal, chunks, captured):
    """Optional insert within the terminal transaction. Never update a previous seal."""
    if captured is None or not connection.in_atomic_block or not current.citations:
        return False
    try:
        with receipt_scope(user.pk, current.pk):
            run = ConversationRun.objects.select_related('conversation', 'replay_record').get(
                pk=current.pk, status='completed', concurrency_generation=current.concurrency_generation)
            _check(seal.sha256 == run.replay_record.sha256)
            _check_set(run, run.replay_record, chunks)
            identity = evidence_identity(user, run, chunks)
            _check(captured == _Capture(user.pk, run.pk, run.concurrency_generation, identity))
            digest = _bound_digest(user.pk, run, run.replay_record, identity)
            EvidenceReceipt.objects.create(owner_id=user.pk, run_id=run.pk, digest=digest)
            return True
    except _unavailable as exc:
        # The savepoint is rolled back. Never retry with a weaker identity.
        logger.info('evidence_receipt_skipped run=%s reason=%s', current.pk, type(exc).__name__)
        return False


@dataclass(frozen=True)
class _Lease:
    owner: int
    current: int
    generation: int
    previous: int
    receipt: str
    original_rows: tuple
    current_rows: tuple
    current_identity: str

    def checkpoint(self):
        # Recovery takes a new execution lease but must see exactly the same
        # original and new sources. No prior text or grant details in a draft.
        return _digest(['originals-draft/v1', self.owner, self.current, self.previous,
                        self.receipt, self.current_identity])

    def valid(self, user, run):
        """An additional denial gate, checked with the ordinary live run guards."""
        try:
            with transaction.atomic():
                _check((user.pk, run.pk, run.concurrency_generation, run.status)
                       == (self.owner, self.current, self.generation, 'running'))
                prior = ConversationRun.objects.select_related('conversation', 'replay_record').get(
                    pk=self.previous, conversation_id=run.conversation_id, conversation__owner=user)
                original = evidence_identity(user, run, self.original_rows)
                _check(_bound_digest(user.pk, prior, prior.replay_record, original)
                       == self.receipt == read_receipt(user.pk, self.previous))
                # A new search may have introduced further evidence. Even those
                # documents must still have the exact grants seen at dispatch.
                if self.current_rows:
                    _check(evidence_identity(user, run, self.current_rows) == self.current_identity)
                return ConversationRun.objects.filter(
                    pk=self.current, conversation__owner=user, conversation__deleted_at__isnull=True,
                    conversation_id=prior.conversation_id, concurrency_generation=self.generation,
                    status='running', content_retired_at__isnull=True).exists()
        except _unavailable:
            return False


def _project(user, run, chunks, memory, history_sources, question, prompt, inherited):
    from .answer_generation import cited_prompt
    from .history import _retry_scope
    from .services import _citation
    turn, = memory
    previous_id, sha = turn.history_identity
    _check(_key(previous_id) and previous_id < run.pk and run.status == 'running')
    receipt = read_receipt(user.pk, previous_id)
    _check(receipt)
    seal = _authorized_snapshot(user, previous_id)
    previous = seal.run
    _check(previous.conversation_id == run.conversation_id and seal.sha256 == sha
           and _retry_scope(previous) == _retry_scope(run)
           and (run.temporal_mode, run.query_as_of, run.applicability_context)
           == (previous.temporal_mode, previous.query_as_of, previous.applicability_context)
           and dict(turn) == {'question': previous.question, 'answer': previous.answer})
    history = {row.pk: row for row in history_sources}
    originals = {}
    for source in seal.sources:
        if 'retrieval' in source:
            row = copy(history[source['chunk_id']])
            row.replay_index = source['retrieval']
            originals[row.pk] = row
    original_rows = tuple(originals.values())
    _check_set(previous, seal, original_rows)
    positions = {row.evidence_reference: i for i, row in enumerate(chunks, 1)}
    _check(len(positions) == len(chunks) and chunks)
    # A valid proof for a row is not proof for a separately supplied prompt.
    _check(prompt == cited_prompt(question, chunks, memory, citations=[_citation(row) for row in chunks],
                                  allow_uncited=True))
    mapping = {i: positions.get(c['chunk_id']) for i, c in enumerate(previous.citations, 1)}
    projected = project_prompt(prompt, question, memory, mapping)
    _check(projected)
    identity = evidence_identity(user, run, original_rows)
    _check(_bound_digest(user.pk, previous, seal, identity) == receipt)
    current = []
    for source in chunks:
        row = copy(source)
        if inherited:
            # Only a historical selection may recover the exact old index proof.
            # A fresh search without a proof cannot borrow one from history.
            original = originals[row.pk].replay_index
            _check(getattr(row, 'replay_index', original) == original)
            row.replay_index = original
        if row.pk in originals:
            _check(row.replay_index == originals[row.pk].replay_index)
        current.append(row)
    current_identity = evidence_identity(user, run, current)
    if originals.keys() == {row.pk for row in current}:
        _check(current_identity == identity)
        current = []
    lease = _Lease(user.pk, run.pk, run.concurrency_generation, previous_id, receipt,
                   original_rows, tuple(current), current_identity)
    return projected, lease


def prepare_reuse(user, run, chunks, memory, history_sources, question, prompt, *, inherited=False):
    """On any missing or stale proof use the original, independently guarded prompt."""
    if len(memory) == 1 and history_sources and chunks:
        try:
            with transaction.atomic():
                return _project(user, run, chunks, memory, history_sources, question, prompt, inherited)
        except _unavailable as exc:
            logger.debug('evidence_projection_skipped run=%s reason=%s', run.pk, type(exc).__name__)
    return prompt, None
