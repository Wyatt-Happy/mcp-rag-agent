"""Best-effort private DOCX projections while an automatic upload is in progress.

No OCR, durable parser output, model selection fallback, or publication here.
Only a formal, readmitted parse can match vectors against final input digests.
"""
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Event, Lock, Thread, Timer
from time import monotonic
from types import SimpleNamespace
from urllib.parse import urlsplit

from django.conf import settings
from django.db import connections, transaction

from . import automatic_intake, storage
from .docx_prefix_package import PREFIX_BYTES, native_package
from .models import UploadSession

logger = logging.getLogger(__name__)
_SEND = BoundedSemaphore(2)
_WORK = BoundedSemaphore(1)
_LOCK = Lock()
# One same-process handoff. Never store chunks, filenames, tokens or original bytes.
_SLOT = {}
_TTL = 3600
_MAX_ROWS = 20_000
# Windows holds an exclusive volume lock for the entire child invocation.
# Starting a speculative parser there would block the next append.
_CAN_OVERLAP_WRITES = os.name == 'posix'


def _binding(session):
    frozen = [session.pk, session.user_id, session.upload_id.hex, session.name,
              session.total_size, session.source_fingerprint, session.staging_key]
    return hashlib.sha256(json.dumps(frozen, separators=(',', ':')).encode()).hexdigest()


def _schedule(slot, function, args):
    # Neither a slow broker nor a single-worker queue should hold up normal traffic.
    if not slot.acquire(blocking=False):
        return

    def run():
        try:
            function(*args)
        except Exception as exc:
            logger.info('Optional DOCX prefix skipped (%s)', type(exc).__name__)
        finally:
            slot.release()
            connections.close_all()

    try:
        Thread(target=run, daemon=True, name='docx-prefix').start()
    except RuntimeError:
        slot.release()


def _notify(*args):
    from ingestion.tasks import _broker_allowed
    from .tasks import warm_docx_prefix
    if _broker_allowed():
        warm_docx_prefix.apply_async(args=args, retry=False, expires=90)


def after_append(session, previous):
    if (_CAN_OVERLAP_WRITES and previous < PREFIX_BYTES <= session.received_size < session.total_size
            and session.total_size >= 2 * PREFIX_BYTES and session.name.lower().endswith('.docx')
            and re.fullmatch(r'sha256-parts-v1:[a-f0-9]{64}', session.source_fingerprint)
            and getattr(settings, 'MCP_RAG_MINERU_LOCAL_API_URL', '')):
        args = (session.pk, session.routing_revision, _binding(session))
        transaction.on_commit(lambda: _schedule(_SEND, _notify, args), robust=True)


def start(session_id, revision, binding):
    if (_CAN_OVERLAP_WRITES and all(type(v) is int and v > 0 for v in (session_id, revision))
            and type(binding) is str and re.fullmatch('[0-9a-f]{64}', binding)):
        _schedule(_WORK, _prepare, (session_id, revision, binding))


class _UploadComplete(Exception):
    """Do not submit further batches. Finished batches still require full admission."""


def _current(session_id, revision, binding, *, library=None):
    from identity.administration import current_administrator
    from ingestion.services import _require_parser_service_account
    from knowledge_bases.services import visible_to
    from operations.recovery_gate import recovery_locked
    from operations.resource_pressure import require_resource_capacity
    from .intake_assignment import default_intake_target
    from .intake_classification import _subject
    from .model_dependencies import require_upload_models
    from .upload_group_sharing import contribution_group, group_share_projection

    s = UploadSession.objects.select_related('user').filter(
        pk=session_id, intake_mode='automatic', received_size__gte=PREFIX_BYTES,
        model_interrupted_at=None).first()
    if (not s or s.total_size < 2 * PREFIX_BYTES or not s.name.lower().endswith('.docx')
            or not re.fullmatch(r'sha256-parts-v1:[a-f0-9]{64}', s.source_fingerprint)
            or _binding(s) != binding or s.staging_key != f'staging/automatic/{s.upload_id.hex}'
            or recovery_locked() or not settings.MCP_RAG_MINERU_LOCAL_API_URL):
        raise PermissionError
    if (s.received_size == s.total_size and s.status in ('uploading', 'received', 'finished')
            and s.routing_status not in ('cancelled', 'failed')
            and s.security_status not in ('rejected', 'unavailable')):
        raise _UploadComplete
    if (s.status != 'uploading' or s.routing_status != 'pending' or s.routing_revision != revision
            or s.security_status != 'pending' or s.staging_cleanup_pending or s.completed_version_id):
        raise PermissionError
    automatic_intake.require_actor(s.user)
    require_upload_models(s)
    _require_parser_service_account()
    if library is None:
        target = default_intake_target()
        if not target:
            raise PermissionError
        library = target[1]
    # The installation receipt is verified once. Recheck the target and grant
    # per batch without replaying three full installation audit logs per call.
    if (not type(library).objects.filter(pk=library.pk, policy_version=library.policy_version,
            project__default_intake_knowledge_base_id=library.pk, recovery_content_pending=False,
            recovery_authorization_pending=False).exists()
            or current_administrator(s.user) is None
            and not visible_to(s.user, 'upload').filter(pk=library.pk).exists()
            or automatic_intake.bound_reservation(s).state != 'reserved'):
        raise PermissionError
    share = group_share_projection(s)
    if share:
        if share['status'] != 'pending':
            raise PermissionError
        contribution_group(s.user, share['group_id'])
    require_resource_capacity('parse')
    require_resource_capacity('publish')
    return s, library, (_subject(s.user), library.pk, share)


def _prefix(key):
    path = storage.object_path(key)
    if path != storage.object_root() / key:
        raise PermissionError
    with path.open('rb') as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not os.path.samestat(info, path.lstat())):
            raise PermissionError
        raw = source.read(PREFIX_BYTES)
        if len(raw) != PREFIX_BYTES:
            raise ValueError('prefix_incomplete')
        return raw


def _extract(package, version, allowed):
    from ingestion.services import (_auxiliary_parser_product, _freeze_process_config,
                                    copy_tokenizer, parser_resource_limits)
    from operations.disk_space import VolumeWriteBudget

    config, digest, _, parser = _freeze_process_config(version, 'docx')
    if parser != 'docx' or config.get('external_model') or not allowed():
        return []
    limits = parser_resource_limits('docx')
    limits['output_bytes'] = min(limits['output_bytes'], 64 * 1024**2)
    deadline = monotonic() + min(30, limits['wall_seconds'])
    if len(package) > limits['input_bytes']:
        return []
    request = {'version_id': version.pk, 'source_sha256': hashlib.sha256(package).hexdigest(),
               'parser': 'docx', 'task_id': 0, 'attempt': 0, 'process_config': config,
               'config_digest': digest, 'settings': {k: getattr(settings, k) for k in (
                   'MCP_RAG_MAX_ARCHIVE_ENTRIES', 'MCP_RAG_MAX_ARCHIVE_EXPANDED_BYTES', 'MCP_RAG_MAX_ARCHIVE_RATIO')}}
    size = len(package) + limits['output_bytes'] + (32 * 1024**2 if config.get('tokenizer_snapshot') else 0)
    with VolumeWriteBudget(storage.object_root(), size) as budget, \
            TemporaryDirectory(prefix='parser-prefix-', dir=storage.object_root()) as folder:
        root = Path(folder)
        snapshot = root / 'source'
        with snapshot.open('xb') as output:
            budget.write(output, package)
        snapshot.chmod(0o400)
        if config.get('tokenizer_snapshot'):
            copy_tokenizer(config['tokenizer_snapshot'], root, budget=budget)
        chunks, flags, _ = _auxiliary_parser_product(
            request, snapshot, root / 'output', limits, allowed, deadline, budget)
    if 'xml_external_entity' in flags:
        return []
    return chunks[:_MAX_ROWS]


def _prepare(session_id, revision, binding):
    from ingestion.docx_warm import DocxWarm, _local_gpu
    from ingestion.pipeline_pressure import interactive_busy
    from retrieval import embedding_pipeline
    from retrieval.models import IndexGeneration

    if interactive_busy():
        return
    s, library, owner = _current(session_id, revision, binding)
    snapshot = embedding_pipeline.index_embedding_configuration(for_write=True)
    config, fingerprint = snapshot
    if (not fingerprint or not _local_gpu(config)
            or urlsplit(config['endpoint']).hostname != '127.0.0.1'):
        return
    prefix = _prefix(s.staging_key)
    package = native_package(prefix)
    if not package:
        return
    prefix_sha = hashlib.sha256(prefix).digest()
    del prefix
    # Only the text projection of a first version is speculative. This object
    # has no database identity and cannot save or reference a formal version.
    version = SimpleNamespace(pk=s.pk, version=1, standard_number='',
        document=SimpleNamespace(pk=None, name=s.name, knowledge_base=library, standard_number=''))

    def allowed():
        return (_current(session_id, revision, binding, library=library)[2] == owner
                and not interactive_busy())

    chunks = _extract(package, version, allowed)
    if not chunks or not allowed():
        return
    warm = DocxWarm(version)
    warm.deadline = monotonic() + 120
    stop = Event()
    embedder = embedding_pipeline.generation_embedder(
        IndexGeneration(embedding_configuration=config, embedding_version=fingerprint),
        input_type='document', deadline=warm.deadline, cancelled=stop)
    # Arm the one-shot handoff before computing. If a fast upload reaches
    # formal parsing mid-batch it can already take every completed window.
    timer = Timer(_TTL, _expire, args=(session_id, binding))
    timer.daemon = True
    with _LOCK:
        for previous in _SLOT.values():
            previous[-2].set()
            previous[-1].cancel()
        _SLOT.clear()
        timer.start()
        _SLOT[session_id] = (binding, revision, owner, snapshot, prefix_sha,
                             warm.vectors, monotonic()+_TTL, stop, timer)
    try:
        warm._collect(chunks, allowed, stop, embedder, fingerprint, warm.vectors, None)
        if not warm.vectors or not allowed():
            _expire(session_id, binding)
            return
    except _UploadComplete:
        pass
    except Exception:
        if monotonic() < warm.deadline or not warm.vectors:
            _expire(session_id, binding)
            raise
    logger.info('DOCX upload %s: %s private projections prepared', session_id, len(warm.vectors))


def _expire(session_id, binding):
    with _LOCK:
        if session_id in _SLOT and _SLOT[session_id][0] == binding:
            _SLOT[session_id][-2].set()
            _SLOT[session_id][-1].cancel()
            _SLOT.clear()


def take_prefix_vectors(version, snapshot, allowed):
    """Consume once. Formal ingestion separately rechecks each exact projection before seed."""
    from .intake_classification import _subject
    try:
        with _LOCK:
            entry = _SLOT.pop(version.source_upload_id, None)
        if not entry:
            return {}
        binding, revision, owner, original, prefix_sha, vectors, expires, stop, timer = entry
        stop.set()
        timer.cancel()
        # Snapshot only completed dict updates. A late response cannot add to
        # the formal parse buffer or mutate its vectors.
        vectors = vectors.copy()
        if original != snapshot or monotonic() >= expires or not allowed():
            return {}
        session = UploadSession.objects.select_related('user', 'classification').get(
            pk=version.source_upload_id, status='finished', routing_status='assigned',
            intake_mode='automatic', completed_version_id=version.pk, document_id=version.document_id,
            user_id=version.document.created_by_id, knowledge_base_id=owner[1],
            total_size=version.size, received_size=version.size, sha256=version.sha256,
            model_interrupted_at=None)
        # Receipt and assignment each advance once, plus claim and transition per attempt.
        if (session.routing_revision != revision + 2 + 2 * session.classification.attempts
                or session.security_status not in ('passed', 'not_performed')
                or version.document.knowledge_base_id != owner[1]
                or version.object_key != f'objects/{owner[1]}/{session.sha256[:2]}/{session.upload_id.hex}'
                or _binding(session) != binding or _subject(session.user) != owner[0]
                or hashlib.sha256(_prefix(version.object_key)).digest() != prefix_sha
                or not allowed()):
            return {}
        return vectors
    except Exception as exc:
        logger.info('Optional DOCX prefix unavailable (%s)', type(exc).__name__)
        return {}
