"""Transfer a committed prefix between two runs without transferring a grant.

An ordinary stream reconnect retains its own execution lease. An explicit stop
is different: it is terminal, and a later user request owns a fresh run, scope,
and generation. Only the accepted plan and proofs of finished work can cross.
"""
from dataclasses import dataclass

from django.core.signing import BadSignature, Signer
from django.db import transaction
from documents.read_binding import bind_read_service

from . import turn_tasks
from .automatic_scope import run_library_ids, run_version_ids
from .business_receipts import (
    SUPPLEMENT_RECEIPT_EVENT, business_hidden_tasks, read_business_receipts, record_business_dependencies,
    record_business_receipt,
)
from .history import _retry_interrupted, _retry_scope
from .models import ConversationExecution, ConversationMessage, ConversationRun
from .replay import Unreplayable, _digest, _scope_fingerprint, freeze_retrieval


_SALT = 'conversation.stopped_turn/v1'


def _finished(run):
    return [item for item in turn_tasks.task_snapshot(run, through=run.last_event_sequence)
            if item['status'] == 'completed']


def progress_token(run, tasks, original, capture, *, operations, inherited):
    """Called under the same lock as the message and completion event."""
    if len(tasks) < 2 or not turn_tasks.staged_turn(run) or run.task_kind != 'qa':
        return None
    completed = _finished(run)
    if len(completed) == len(tasks) or any(item.get('final_summary') for item in completed):
        return None
    supplements = dict(inherited)
    for number in run.clarification_request.filter(
            state='answered', task_id__in=[item['task_id'] for item in tasks]
    ).values_list('task_id', flat=True):
        supplements[str(number)] = run.pk
    return Signer(salt=_SALT).sign_object({
        'run': run.pk, 'generation': run.concurrency_generation, 'scope': _scope_fingerprint(run),
        'question': _digest(run.question), 'original': _digest(original), 'tasks': tasks,
        'completed': _digest(completed), 'through': run.last_event_sequence,
        'sources': capture.get('sources', []), 'candidates': capture.get('candidates', []),
        'operations': operations, 'supplements': supplements,
    }, compress=True)


def renew_progress(run, state):
    """Re-sign an existing committed prefix when an expired lease is reclaimed."""
    if not state or not state.get('progress'):
        return
    signer = Signer(salt=_SALT)
    try:
        proof = signer.unsign_object(state['progress'])
        if (proof['run'] != run.pk or proof['generation'] != run.concurrency_generation - 1
                or proof['scope'] != _scope_fingerprint(run) or proof['completed'] != _digest(_finished(run))):
            raise BadSignature
    except (BadSignature, TypeError, ValueError, KeyError, AttributeError, Unreplayable):
        state.pop('progress', None)
        return
    proof['generation'] = run.concurrency_generation
    state['progress'] = signer.sign_object(proof, compress=True)


def clarified_progress(run, row):
    """The clarification transaction owns the new generation before SSE opens."""
    checkpoint = row.checkpoint
    if not row.task_id or len(checkpoint['tasks']) < 2 or not turn_tasks.staged_turn(run):
        return {}
    inherited = checkpoint.get('inherited', {})
    token = progress_token(run, checkpoint['tasks'], checkpoint['effective_question'], checkpoint['capture'],
                           operations=[], inherited=inherited)
    return {'progress': token, 'inherited': inherited}


def stop_execution(run, *, resumable):
    """Discard all in-flight state, including draft text and current tool arguments."""
    rows = ConversationExecution.objects.select_for_update().filter(run=run)
    saved = {}
    if resumable:
        checkpoint = rows.filter(generation=run.concurrency_generation).values_list('checkpoint', flat=True).first()
        if isinstance(checkpoint, dict) and checkpoint.get('progress'):
            saved = {'stopped_turn': checkpoint['progress']}
    rows.update(checkpoint=saved)


def inherited_supplements(user, run, origins):
    from .clarification import summary_supplements
    from .services import _still_allowed

    result = {}
    for pk in sorted(set(origins.values())):
        source = ConversationRun.objects.select_related('conversation').filter(
            pk=pk, pk__lt=run.pk, conversation_id=run.conversation_id, conversation__owner=user,
            conversation__deleted_at__isnull=True, content_retired_at__isnull=True).first()
        ids = {int(key) for key, origin in origins.items() if origin == pk}
        if (not source or not _retry_interrupted(source) or source.task_kind != run.task_kind
                or source.scope_mode != run.scope_mode or source.temporal_mode != run.temporal_mode
                or source.query_as_of != run.query_as_of or source.applicability_context != run.applicability_context
                or _retry_scope(source) != _retry_scope(run) or not _still_allowed(user, source)):
            raise PermissionError('Previous response unavailable')
        hidden = business_hidden_tasks(user, source)
        if None in hidden or ids.intersection(hidden):
            raise PermissionError('Previous response unavailable')
        rows = summary_supplements(source, ids)
        if rows.keys() != ids:
            raise PermissionError('Previous response unavailable')
        result.update(rows)
    return result


def resumed_supplements(user, run, anchor, hidden):
    """Recover only replies actually carried into this run, never a restart's old inputs."""
    rows = list(run.events.filter(event_type=SUPPLEMENT_RECEIPT_EVENT,
        sequence__lte=run.last_event_sequence).values_list('payload', flat=True)[:2])
    if not rows:
        return []
    try:
        payload, = rows
        proof = Signer(salt=_SALT + '.replies').unsign_object(payload['token'])
        if (proof['run'] != run.pk or proof['scope'] != _scope_fingerprint(run)
                or proof['anchor'] != anchor[0] or proof['original'] != _digest(anchor[1])):
            raise BadSignature
        answers = inherited_supplements(user, run, proof['origins'])
        if proof['digest'] != _digest(list(answers.items())):
            raise BadSignature
        return [reply for number, reply in answers.items() if number not in hidden]
    except (BadSignature, AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise PermissionError('Previous response unavailable') from None


def unfinished_clarification(user, run, tasks, origins, completed):
    """Use the user's accepted reply without fabricating a new message or grant."""
    pending = {int(i) for i in origins} - completed
    if not pending:
        return None
    from .models import ConversationClarification

    if len(pending) != 1:
        raise PermissionError('Invalid clarification sequence')
    number, = pending
    answers = inherited_supplements(user, run, origins)
    row = ConversationClarification.objects.filter(run_id=origins[str(number)], task_id=number,
        state='answered', kind='missing_condition').select_related('answer_message').first()
    if (not row or row.answer_message.content != answers[number]
            or row.question != tasks[number - 1].get('clarification', {}).get('question')):
        raise PermissionError('Invalid clarification binding')
    return row


@dataclass
class StoppedTurn:
    source: ConversationRun
    tasks: list
    completed: list
    proof: dict
    references: dict
    replies_digest: str

    @property
    def selected(self):
        return run_library_ids(self.source, require_selected=True)

    def announced(self):
        finished = {item['task_id'] for item in self.completed}
        return [task for task in self.tasks if task.get('kind') != 'final'
                or set(task['depends_on']).issubset(finished)]


def _match_messages(run, completed):
    messages = {message.pk: message for message in ConversationMessage.objects.filter(
        pk__in=[item['message_id'] for item in completed], conversation_id=run.conversation_id,
        run__content_retired_at__isnull=True, run_id__lte=run.pk, role=ConversationMessage.Role.ASSISTANT)}
    return len(messages) == len(completed) and all(
        item['message_id'] in messages and messages[item['message_id']].content == item['answer']
        and messages[item['message_id']].citations == item['citations'] for item in completed)


def stopped_turn(user, run, anchor, *, web_allowed):
    """The caller resolves the effective original with continuation_target first."""
    from .services import _still_allowed

    if not anchor or not turn_tasks.staged_turn(run) or run.task_kind != 'qa':
        return None
    source = ConversationRun.objects.select_related('conversation').filter(
        conversation_id=run.conversation_id, conversation__owner=user, conversation__deleted_at__isnull=True,
        pk__lt=run.pk).order_by('-pk').first()
    if (not source or source.content_retired_at or not _retry_interrupted(source)
            or source.task_kind != run.task_kind or source.scope_mode != run.scope_mode
            or source.temporal_mode != run.temporal_mode or source.query_as_of != run.query_as_of
            or source.applicability_context != run.applicability_context or _retry_scope(source) != _retry_scope(run)
            or source.scope_snapshot['bounds'] != run.scope_snapshot['bounds']
            or source.pk != anchor[0] and turn_tasks.continuation_link(source).get('anchor_run_id') != anchor[0]):
        return None
    checkpoint = ConversationExecution.objects.filter(run=source, generation=source.concurrency_generation
        ).values_list('checkpoint', flat=True).first()
    if not isinstance(checkpoint, dict) or not isinstance(checkpoint.get('stopped_turn'), str):
        return None
    try:
        proof = Signer(salt=_SALT).unsign_object(checkpoint['stopped_turn'])
        if (proof['run'] != source.pk or proof['generation'] != source.concurrency_generation
                or proof['scope'] != _scope_fingerprint(source) or proof['question'] != _digest(source.question)
                or proof['original'] != _digest(anchor[1]) or proof['through'] > source.last_event_sequence
                or not _still_allowed(user, source)
                or bool(run_library_ids(source, require_selected=True)) != bool(run_library_ids(run))
                or not set(run_library_ids(source, require_selected=True)).issubset(run_library_ids(run))):
            return None
        versions = run_version_ids(run)
        tasks = proof['tasks']
        completed = _finished(source)
        ids = {item['task_id'] for item in completed}
        if (not 1 < len(tasks) <= turn_tasks.MAX_TASKS
                or any(item['task_id'] != i for i, item in enumerate(tasks, 1))
                or proof['completed'] != _digest(completed) or not _match_messages(source, completed)
                or any(not set(tasks[i - 1].get('depends_on', ())).issubset(ids) for i in ids)
                or versions is not None and (any(row['version_id'] not in versions for row in proof['sources'])
                    or any(not set(task.get('document_version_ids', ())).issubset(versions) for task in tasks))
                or not web_allowed and any(task.get('web') or task['intent'] == 'web' for task in tasks)):
            return None
        if not {int(i) for i in proof['supplements']} <= set(range(1, len(tasks) + 1)):
            return None
        replies = inherited_supplements(user, run, proof['supplements'])
        references = read_business_receipts(source, through=proof['through'])
        if business_hidden_tasks(user, source):
            return None
        return StoppedTurn(source, tasks, completed, proof, {i: refs for i, refs in references.items() if i in ids},
                           _digest(list(replies.items())))
    except (BadSignature, Unreplayable, TypeError, ValueError, KeyError, IndexError, PermissionError, RecursionError):
        return None


@bind_read_service('read')
def restore_completed(user, run, stopped, anchor, *, capture, history_sources, catalog,
                      web_allowed, remember, emit):
    """Rebind proofs to this run before making *any* inherited output visible."""
    from .history import continuation_target
    from .services import (
        RunConflict, _attach_parent_context, _execution_sources, _freeze_sources,
        _synthesis_sources, attach_source_contexts,
    )

    proof = stopped.proof
    ids = {item['task_id'] for item in stopped.completed}
    versions = run_version_ids(run)
    if stopped.references and (not catalog or not all(catalog.can_read_reference(ref)
            for refs in stopped.references.values() for ref in refs)):
        raise RunConflict('access_revoked')
    events = []
    with transaction.atomic():
        if continuation_target(user, run) != anchor:
            raise RunConflict('access_revoked')
        current = stopped_turn(user, run, anchor, web_allowed=web_allowed)
        if (not current or current.proof != proof or current.references != stopped.references
                or current.replies_digest != stopped.replies_digest):
            raise RunConflict('access_revoked')
        run = _freeze_sources(user, run.pk, proof['sources'], extend=True,
                              execution_generation=run.concurrency_generation)
        try:
            restored = _execution_sources(user, run, proof['sources'])
            chunks = [restored[int(candidate['candidate_id'].split(':')[1])] for candidate in proof['candidates']]
            _attach_parent_context(user, chunks, version_ids=versions)
            attach_source_contexts(user, run, chunks)
            lookup = {chunk.evidence_reference: chunk for chunk in chunks}
            bindings = {row['task_id']: [(lookup[c['chunk_id']], c) for c in row['citations']
                        if c.get('kind') != 'web'] for row in stopped.completed}
            _synthesis_sources(user, run, sorted(ids), bindings, version_ids=versions)
        except (PermissionError, KeyError, ValueError, Unreplayable):
            raise RunConflict('access_revoked') from None
        freeze_retrieval(capture, chunks, proof['original'], history_sources=history_sources)
        capture['tool_trace'].insert(0, 'conversation.route')
        if any(c.get('kind') == 'web' for row in stopped.completed for c in row['citations']):
            capture['tool_trace'].append('web.search')
        if any(task['task_id'] in ids and task.get('kind') == 'synthesis' for task in stopped.tasks):
            capture['tool_trace'].append('conversation.synthesis')
        run = _freeze_sources(user, run.pk, capture['sources'], extend=True,
                              execution_generation=run.concurrency_generation)
        if proof['supplements']:
            # Keep a binding after the execution lease is cleared. Never copy
            # a user message into another run or publish its private receipt.
            token = Signer(salt=_SALT + '.replies').sign_object({
                'run': run.pk, 'scope': _scope_fingerprint(run), 'anchor': anchor[0],
                'original': proof['original'], 'origins': proof['supplements'], 'digest': current.replies_digest,
            })
            emit(SUPPLEMENT_RECEIPT_EVENT, {'token': token})
        for task in stopped.announced():
            events.append(emit('task', turn_tasks.public_task(task)))
        # No fictitious tool events, answer deltas, charges, or new assistant
        # messages. The task snapshot references the actual original message.
        live = set(stopped.references)
        for row in stopped.completed:
            number = row['task_id']
            for reference in stopped.references.get(number, ()):
                record_business_receipt(run, number, reference, user=user,
                                        execution_generation=run.concurrency_generation)
            parents = live.intersection(stopped.tasks[number - 1].get('depends_on', ()))
            if parents:
                record_business_dependencies(run, number, parents, user=user,
                                             execution_generation=run.concurrency_generation)
                live.add(number)
            task = turn_tasks.public_task(stopped.tasks[number - 1])
            events.append(emit('task', {**task, 'status': 'running'}))
            events.append(emit('task', row))
        run.refresh_from_db()
        run.answer = '\n\n'.join(row['answer'] for row in stopped.completed)
        run.citations = [{**c, 'task_id': row['task_id']} for row in stopped.completed for c in row['citations']]
        run.save(update_fields=['answer', 'citations'])
        token = progress_token(run, stopped.tasks, anchor[1], capture, operations=proof['operations'],
                               inherited=proof['supplements'])
        # The initial signed plan can predate calculation. An empty list at
        # that point is not evidence that preparation has already completed.
        prepared = bool(proof['operations'] or stopped.completed or proof['supplements'])
        remember({'stage': 'planned', 'tasks': stopped.tasks, 'effective_question': anchor[1],
                  'context_action': 'continue_previous', 'capture': capture, 'progress': token,
                  'inherited': proof['supplements'], **({'operations': proof['operations']} if prepared else {})})
    return run, events
