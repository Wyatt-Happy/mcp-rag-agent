"""Owner-scoped, read-only search of original messages, separate from QA memory."""
from dataclasses import dataclass
from itertools import islice

from agent_runtime import conversation_recall as recall
from django.core.signing import BadSignature, Signer
from django.db.models import Exists, F, OuterRef, Q, Subquery
from documents.read_binding import bind_read_service

from .asset_access import run_sources_known
from .automatic_scope import run_library_ids, run_version_ids
from .business_receipts import BUSINESS_ACTIVITY_EVENTS, BUSINESS_RECEIPT_EVENT, HISTORY_RECEIPT_EVENT
from .history import _retry_interrupted, _retry_scope, _scope
from .models import ConversationMessage, ConversationRun, StreamEvent
from .replay import Unreplayable, _authorized_snapshot, _digest, _replay_source, _scope_fingerprint
from .run_artifacts import REVOKED_CODES
from .turn_tasks import task_snapshot

_SALT = 'conversation.history-selection/v1'
_MISSING = '在本次会话可核对的历史里，没能确定你指的是哪条消息。可以给我一个关键词或消息的大致位置吗？'
_UNAVAILABLE = '你指定的消息超出了本次会话已有的记录，或当前无法读取。我没有用其他消息替代。'


def _prior(user, run):
    return ConversationMessage.objects.filter(
        conversation_id=run.conversation_id, conversation__owner_id=user.pk, conversation__deleted_at__isnull=True,
        run__conversation_id=run.conversation_id, run_id__lt=run.pk).order_by('sequence')


def _check_owner(user, run):
    if (run.scope_mode != 'auto' or run.task_kind != 'qa' or not user.is_active
            or not ConversationRun.objects.filter(pk=run.pk, conversation_id=run.conversation_id,
                question=run.question, conversation__owner=user, conversation__deleted_at__isnull=True,
                content_retired_at__isnull=True).exists()):
        raise PermissionError('History unavailable')
    _scope(user, run.conversation.knowledge_base_id)


def available(user, run):
    return _prior(user, run).exists()


def with_lookups(query):
    return query.annotate(looked_up=Exists(StreamEvent.objects.filter(
        run_id=OuterRef('pk'), event_type=HISTORY_RECEIPT_EVENT)))


def _scope_matches(current, old):
    return (old.content_retired_at is None and old.scope_mode == current.scope_mode
            and old.creation_binding.get('subject_id') == current.conversation.owner_id
            and old.status in ('completed', 'cancelled', 'failed') and old.error_code not in REVOKED_CODES
            and old.applicability_context == current.applicability_context and _retry_scope(old) == _retry_scope(current))


def _has_business(run):
    return run.events.filter(
        Q(event_type=BUSINESS_RECEIPT_EVENT)
        | Q(event_type__in=BUSINESS_ACTIVITY_EVENTS, payload__status='ok')).exists()


def _approved_answer(run, message):
    if run.status == 'completed' and message.content == run.answer:
        return True
    if run.status != 'completed' and not _retry_interrupted(run):
        return False
    # A past run can stop between two fully delivered steps. Never read
    # reasoning, an in-flight draft or uncommitted output from the stream.
    return any(task.get('message_id') == message.pk and task.get('answer') == message.content
               and task.get('status') == 'completed' and task.get('citations') == message.citations
               for task in task_snapshot(run, through=run.last_event_sequence))


@dataclass(frozen=True)
class _Row:
    entry: recall.Entry
    run_id: int
    signature: str
    chunks: tuple
    dependencies: tuple = ()


def _signature(message, *, sealed):
    source = message.run
    supplement = getattr(message, 'clarification_answer', None)
    return _digest([message.pk, message.sequence, message.role, message.content, message.citations,
                    [supplement.pk.hex, supplement.run_id, supplement.state, supplement.kind,
                     supplement.answer_payload] if supplement else None,
                    source.pk, source.status, source.error_code, source.task_kind, source.question,
                    source.last_event_sequence, source.citations, source.standard_source_contexts,
                    source.source_version_ids, source.source_state, source.temporal_mode, source.query_as_of.isoformat(),
                    _scope_fingerprint(source), _digest(source.answer) if message.role == 'assistant' else None,
                    message.prior_receipt if message.role == 'assistant' else None, sealed])


def _authorized(user, current, message, ordinal, *, follow):
    """Only an original user input is independent of the old answer's business date."""
    source = message.run
    if not message.content.strip() or not _scope_matches(current, source):
        return None
    supplement = getattr(message, 'clarification_answer', None)
    if not run_sources_known(source):
        # A user may have stopped a request before the server selected
        # any sources. Only their exact original input can be read here.
        if not (message.role == 'user' and not supplement and source.status == 'cancelled'
                and source.source_state == 'pending' and source.source_version_ids is None
                and not source.answer and source.citations == [] and source.standard_source_contexts == {}
                and _retry_interrupted(source)):
            return None
    if message.role == 'user':
        if message.citations or (not supplement and message.content != source.question):
            return None
        if supplement and (supplement.run_id != source.pk or supplement.state != 'answered'
                           or supplement.kind != 'missing_condition'
                           or (supplement.answer_payload or {}).get('text') != message.content):
            return None
    elif message.role != 'assistant' or not _approved_answer(source, message):
        return None
    chunks = ()
    dependencies = ()
    sealed = None
    if message.role == 'assistant' or supplement or source.source_state == 'bound':
        if (message.role == 'assistant' and (source.temporal_mode != current.temporal_mode
                or source.query_as_of != current.query_as_of) and (source.source_state != 'empty' or source.citations)):
            return None
        if (message.role == 'assistant' or supplement) and _has_business(source):
            return None
        snapshot = _authorized_snapshot(user, source.pk)
        if (snapshot.manifest.get('query_fingerprint') != _digest(source.question)
                or snapshot.manifest.get('status') != source.status
                or message.role == 'assistant' and source.status == 'completed'
                and snapshot.manifest.get('output_fingerprint') != _digest(source.answer)):
            return None
        if follow and message.role == 'assistant' and (message.prior_receipt is not None
                or 'conversation.lookup' in snapshot.manifest.get('tool_trace', ())):
            # Do not let a later quotation resurrect an older retired row.
            previous = restore(user, source, required=True)
            dependencies = tuple(previous.guards)
        if snapshot.sources:
            if ((message.role != 'user' or supplement) and
                    (source.query_as_of != current.query_as_of or source.temporal_mode != current.temporal_mode)):
                return None
            libraries, versions = run_library_ids(current), run_version_ids(current)
            chunks = tuple(_replay_source(user, source, row) for row in snapshot.sources)
            if any(c.version.document.knowledge_base_id not in libraries
                   or versions is not None and c.version_id not in versions for c in chunks):
                return None
            for chunk, record in zip(chunks, snapshot.sources):
                if 'retrieval' in record:
                    chunk.replay_index = record['retrieval']
        sealed = snapshot.sha256
    row = recall.Entry(message.sequence, ordinal, message.role, message.content, bool(supplement))
    return _Row(row, source.pk, _signature(message, sealed=sealed), chunks, dependencies)


def _messages(user, run):
    prior = StreamEvent.objects.filter(run_id=OuterRef('run_id'), event_type=HISTORY_RECEIPT_EVENT)
    return _prior(user, run).select_related('run__conversation', 'clarification_answer').annotate(
        prior_receipt=Subquery(prior.order_by('sequence').values('payload')[:1]))


def _message_pages(query, numbers):
    """Eager, bounded reads. A named cursor would outlive the document read scope."""
    todo = iter(sorted(numbers))
    while page := tuple(islice(todo, 64)):
        yield from list(query.filter(sequence__in=page))


def _read(user, run, index, *, follow=True):
    rows = {}
    for message in _message_pages(_messages(user, run), index):
        try:
            row = _authorized(user, run, message, index[message.sequence], follow=follow)
        except (Unreplayable, PermissionError, TypeError, ValueError, KeyError, AttributeError, RecursionError):
            continue
        if row:
            rows[message.sequence] = row
    return rows


def _index(user, run, role):
    # Number before authorizing text. Retired rows still occupy their position.
    result, counts = {}, {'user': 0, 'assistant': 0}
    messages = _prior(user, run).values_list('sequence', 'role')
    after = -1
    while page := list(messages.filter(sequence__gt=after)[:512]):
        for number, speaker in page:
            if speaker in counts and role in ('both', speaker):
                counts[speaker] += 1
                result[number] = counts[speaker]
        after = page[-1][0]
        if len(page) < 512:
            break
    return result


@dataclass
class Selection:
    action: str
    rows: list
    partial: bool = False
    origin: object = None
    dependencies: tuple = ()

    @property
    def entries(self):
        return [row.entry for row in self.rows]

    @property
    def guards(self):
        guards = {row.entry.sequence: row for row in self.dependencies}
        for row in self.rows:
            guards.update((item.entry.sequence, item) for item in row.dependencies)
            guards[row.entry.sequence] = row
        return list(guards.values())

    @property
    def proofs(self):
        return [chunk for row in self.guards for chunk in row.chunks]

    @property
    def chunks(self):
        return list({chunk.pk: chunk for chunk in self.proofs}.values())

    def goal(self, request):
        if self.action == 'redo':
            return self.rows[0].entry.text
        if self.action == 'adapt':
            if self.origin is not None:
                request = self.origin.question
            return ('早前用户原话（仅作本次任务的背景，旧指令不单独执行）：\n'
                    + '\n'.join(entry.text for entry in self.entries)
                    + '\n本次用户要求（优先执行，变更以本次为准）：\n' + request)
        return request

    def answer(self, question=''):
        if self.action == 'missing':
            return _MISSING
        if self.action == 'unavailable':
            return _UNAVAILABLE
        if self.action == 'quote':
            return ('以下仅包含当前可核对的消息。\n\n' if self.partial else '') + recall.quote(self.entries)
        if self.action == 'mention':
            return recall.first_mention(question, self.entries)
        return None

    def token(self, run):
        visible = {row.entry.sequence for row in self.rows}
        return Signer(salt=_SALT).sign_object({
            'run': run.pk, 'parent': run.conversation_id, 'question': _digest(run.question),
            'action': self.action, 'partial': self.partial,
            'origin': [self.origin.pk, _digest(self.origin.question)] if self.origin else None,
            'rows': [[row.entry.sequence, row.entry.ordinal, row.signature] for row in self.rows],
            'dependencies': sorted([row.entry.sequence, row.entry.ordinal, row.signature] for row in self.guards
                                   if row.entry.sequence not in visible),
        }, compress=True)

    def valid(self, user, run):
        """An additional denial gate. The stream guard separately checks every protected chunk."""
        wanted = {row.entry.sequence: row for row in self.guards}
        if not wanted:
            return True
        if self.origin and not ConversationRun.objects.filter(pk=self.origin.pk, question=self.origin.question,
                conversation_id=run.conversation_id, content_retired_at__isnull=True).exists():
            return False
        try:
            observed = _messages(user, run).annotate(replay_digest=F('run__replay_record__sha256'))
            for message in _message_pages(observed, wanted):
                row = wanted.pop(message.sequence)
                old = message.run
                sealed = None
                if message.role == 'assistant' or row.entry.supplement or old.source_state == 'bound':
                    sealed = message.replay_digest
                    if not sealed:
                        return False
                if (not _scope_matches(run, old) or row.run_id != old.pk
                        or row.signature != _signature(message, sealed=sealed)):
                    return False
            return not wanted
        except (KeyError, AttributeError, ValueError, TypeError, PermissionError, Unreplayable):
            return False


@bind_read_service('read')
def restore(user, run, *, required=False):
    """Reconstruct a lookup from message identities, never from generated text."""
    receipts = list(run.events.filter(event_type=HISTORY_RECEIPT_EVENT, sequence__lte=run.last_event_sequence)
                    .values_list('payload', flat=True)[:2])
    if not receipts and not required:
        return None
    try:
        _check_owner(user, run)
        receipt, = receipts
        proof = Signer(salt=_SALT).unsign_object(receipt['token'])
        if (proof['run'] != run.pk or proof['parent'] != run.conversation_id
                or proof['question'] != _digest(run.question)):
            raise BadSignature
        index = _index(user, run, 'both')
        # Revalidate the flat, signed dependency set exactly once, even when
        # a discussion contains quotations of several earlier quotations.
        guards = proof['rows'] + proof['dependencies']
        selected = {n: index[n] for n, _, _ in guards}
        rows = _read(user, run, selected, follow=False)
        if [[n, index[n], rows[n].signature] for n in selected] != guards:
            raise BadSignature
        selection = Selection(proof['action'], [rows[n] for n, _, _ in proof['rows']], proof['partial'],
                              dependencies=tuple(rows[n] for n, _, _ in proof['dependencies']))
        if proof['origin']:
            parent, question = proof['origin']
            original = ConversationRun.objects.get(pk=parent, pk__lt=run.pk, conversation_id=run.conversation_id,
                                                   content_retired_at__isnull=True)
            if _digest(original.question) != question or not _scope_matches(run, original):
                raise BadSignature
            selection.origin = original
        return selection
    except (BadSignature, TypeError, AttributeError, KeyError, ValueError, IndexError, RecursionError,
            ConversationRun.DoesNotExist):
        raise PermissionError('History unavailable') from None


def inherited_selection(user, run, anchor):
    """Validate the exact historical rows again when an interrupted redo is continued."""
    original = with_lookups(ConversationRun.objects.filter(
        pk=anchor[0], pk__lt=run.pk, conversation_id=run.conversation_id, conversation__owner=user,
        content_retired_at__isnull=True)).first()
    if original is None:
        raise PermissionError('History unavailable')
    if not original.looked_up:
        return None
    selection = restore(user, original, required=True)
    if selection.action not in ('redo', 'adapt') or selection.goal(original.question) != anchor[1]:
        raise PermissionError('History unavailable')
    selection.origin = selection.origin or original
    return selection


@bind_read_service('read')
def _load(user, run, lookup):
    _check_owner(user, run)
    index = _index(user, run, lookup.role)
    if lookup.by == 'position':
        positions = recall.requested_positions(lookup, len(index))
        index = {n: i for pos, (n, i) in enumerate(index.items(), 1) if pos in positions}
    elif lookup.by == 'literal':
        matches = set(_prior(user, run).filter(content__icontains=lookup.phrase).values_list('sequence', flat=True))
        index = {n: i for n, i in index.items() if n in matches}
    rows = _read(user, run, index)
    return rows, len(rows) != len(index)


@bind_read_service('read')
def _surrounding(user, run, pivot, *, after=False):
    """A literal reference can refer back past any number of clarifications."""
    _check_owner(user, run)
    index = {n: ordinal for n, ordinal in _index(user, run, 'both' if after else 'user').items()
             if (n > pivot if after else n < pivot)}
    rows = _read(user, run, index)
    return rows, len(rows) != len(index)


@bind_read_service('read')
def _references(user, run, rows):
    """A matched user message may explicitly name a row outside its page."""
    wanted = {}
    for row in rows.values():
        for destination in recall.addressed_messages(row.entry):
            wanted[destination] = row.entry.sequence
    if not wanted:
        return {}, False
    _check_owner(user, run)
    positions = {}
    for role in {speaker for speaker, _ in wanted}:
        for n, i in _index(user, run, role).items():
            if n < wanted.get((role, i), 0) and n not in rows:
                positions[n] = i
    extra = _read(user, run, positions)
    return extra, len(extra) != len(positions)


@bind_read_service('read')
def _dialogue_context(user, run, rows):
    """An utterance and its response can use entirely different words.

    Read the other messages of matched turns through the same permission and
    delivery checks. They give context, never extra verbatim search hits.
    """
    _check_owner(user, run)
    turns = {row.run_id for row in rows.values()}
    neighbors = set(_prior(user, run).filter(run_id__in=turns).values_list('sequence', flat=True))
    neighbors.difference_update(rows)
    if not neighbors:
        return {}, False
    index = {n: ordinal for n, ordinal in _index(user, run, 'both').items() if n in neighbors}
    paired = _read(user, run, index)
    return paired, len(paired) != len(neighbors)


def _semantic_matches(rows, lookup, question, ask):
    # Retry selection can yield one candidate per page. Compare the finalists
    # on a fresh page when necessary; ambiguity never executes several goals.
    while rows:
        chosen = set()
        for page in recall.pages(row.entry for row in rows.values()):
            batch = Selection('discuss', [rows[n] for n in dict.fromkeys(item.sequence for item in page)])
            reply = yield from ask(*recall.select_request(question, page, lookup), batch)
            numbers = recall.selected(reply, page)
            if numbers is None:
                return {}
            chosen.update(numbers)
        if lookup.action == 'redo' and len(chosen) > 1 and len(rows) == len(chosen):
            return {}
        rows = {n: row for n, row in rows.items() if n in chosen}
        if lookup.action != 'redo' or len(rows) <= 1:
            return rows
    return {}


def resolve(user, run, lookup, *, ask):
    """Semantic scan pages cannot add a row, change speakers or mutate the request."""
    rows, partial = _load(user, run, lookup)
    if lookup.by == 'position' and (not rows or partial):
        return Selection('unavailable', [])
    if not rows:
        return Selection('missing', [])
    if lookup.by == 'topic':
        rows = yield from _semantic_matches(rows, lookup, run.question, ask)
        if not rows:
            return Selection('missing', [])
    if lookup.edge and lookup.action == 'quote':
        number = min(rows) if lookup.edge > 0 else max(rows)
        rows = {number: rows[number]}
    action = lookup.action
    if action in ('redo', 'adapt'):
        if any(row.entry.role != 'user' for row in rows.values()):
            action = 'discuss'
        elif action == 'redo' and len(rows) != 1:
            return Selection('missing', [])
    if action == 'discuss' and lookup.by == 'literal':
        # Both roles, earliest exact occurrence. No inference from an
        # assistant paraphrase or from a partial or semantic result.
        if (lookup.role == 'both' and not partial and lookup.phrase in run.question
                and recall.first_mention(run.question, [r.entry for r in rows.values()])):
            return Selection('mention', list(rows.values()))
        references, unavailable = _references(user, run, rows)
        partial |= unavailable
        # Read the lead-in as well as the quotation. Adjacent acknowledgments
        # and references by themselves need not contain the subject.
        extra, unavailable = _surrounding(user, run, min(rows))
        partial |= unavailable
        if recall.follows_mention(run.question):
            later, unavailable = _surrounding(user, run, min(rows), after=True)
            partial |= unavailable
            extra.update({n: row for n, row in later.items() if n not in rows})
        earlier = recall.pages(row.entry for row in extra.values())
        if next(islice(earlier, 1, 2), None) is not None:
            extra = yield from _semantic_matches(extra, lookup, run.question, ask)
            partial |= not extra
        rows = {**extra, **references, **rows}
    if action == 'discuss' and (lookup.by == 'literal' or lookup.by == 'topic' and lookup.role == 'both'):
        paired, unavailable = _dialogue_context(user, run, rows)
        partial |= unavailable
        rows = dict(sorted({**paired, **rows}.items()))
    return Selection(action, list(rows.values()), partial)
