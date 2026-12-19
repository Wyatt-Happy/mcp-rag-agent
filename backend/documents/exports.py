"""受权、版本绑定且可撤权的原文批量导出。"""
from __future__ import annotations

import hashlib
import logging
import tempfile
import zipfile
import uuid
from pathlib import Path, PurePosixPath
from threading import BoundedSemaphore, Lock

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.handlers.asgi import ASGIRequest
from django.http import StreamingHttpResponse
from django.db import transaction
from django.utils import timezone
from django.utils.http import content_disposition_header
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from knowledge_bases.services import visible_to
from .models import DocumentEvent, DocumentVersion
from .storage import StorageError, object_path, object_root
from .read_binding import bind_read_service, bind_read_view
from operations.disk_space import VolumeWriteBudget, BudgetedWriter, DiskSpaceError


# Shared by construction and streaming in this application process only.
# Multiple ASGI/WSGI worker processes each own their own two slots.
EXPORT_SLOTS = BoundedSemaphore(2)


class _ExportCapacity:
    def __init__(self, slots):
        self.slots = slots
        self.released = False
        self.lock = Lock()

    def close(self):
        with self.lock:
            if not self.released:
                self.released = True
                self.slots.release()


class ExportIntegrityError(Exception):
    """The immutable source changed or exceeded the export budget."""


def exportable_versions(user, knowledge_base_id, version_ids=None):
    """Return searchable versions whose library currently grants export."""
    allowed = visible_to(user, 'export').filter(pk=knowledge_base_id).values('pk')
    versions = DocumentVersion.objects.filter(
        document__knowledge_base_id=knowledge_base_id,
        document__knowledge_base_id__in=allowed,
        status=DocumentVersion.Status.SEARCHABLE,
        deletion_request__isnull=True,
    )
    if version_ids is not None:
        versions = versions.filter(pk__in=version_ids)
    return versions


@bind_read_service('export')
def _scope_is_current(user, knowledge_base_id, version_ids, bindings=None):
    current = exportable_versions(user, knowledge_base_id, version_ids)
    if current.count() != len(version_ids):
        return False
    from operations.authorization_gate import require_authorization_anchor
    require_authorization_anchor('knowledge_base', knowledge_base_id)
    if bindings is not None:
        for version in current.select_related('document'):
            if bindings.get(version.pk) != (version.sha256, version.size,
                                           version.object_key, version.document.name):
                return False
    return True


def _max_export_bytes():
    return int(getattr(settings, 'MCP_RAG_MAX_EXPORT_BYTES', 512 * 1024 * 1024))


def _member_name(version, used):
    raw = PurePosixPath(version.document.name.replace('\\', '/')).name
    name = raw if raw not in {'', '.', '..'} and not any(ord(char) < 32 for char in raw) else f'version-{version.pk}'
    if name.casefold() not in used:
        used.add(name.casefold())
        return name
    path = Path(name)
    candidate = f'{path.stem}__v{version.pk}{path.suffix}'
    suffix = 1
    while candidate.casefold() in used:
        candidate = f'{path.stem}__v{version.pk}_{suffix}{path.suffix}'
        suffix += 1
    used.add(candidate.casefold())
    return candidate


class _ExportStream:
    def __init__(self, source, user, knowledge_base_id, version_ids, size, bindings, capacity, export_id):
        self.source = source
        self.user = user
        self.knowledge_base_id = knowledge_base_id
        self.version_ids = tuple(version_ids)
        self.size = size
        self.remaining = size
        self.block_size = 64 * 1024
        self.bindings = bindings
        self.capacity = capacity
        self.export_id = export_id
        self.closed = False
        self.close_lock = Lock()

    def __iter__(self):
        return self

    def __next__(self):
        if self.closed:
            raise StopIteration
        if self.remaining == 0:
            self.close()
            raise StopIteration
        try:
            authorized = _scope_is_current(self.user, self.knowledge_base_id, self.version_ids, self.bindings)
            data = self.source.read(self.block_size) if authorized else b''
        except BaseException:
            self.close(interrupted=True)
            raise
        if not authorized:
            self.close()
            raise StopIteration
        if not data:
            self.close()
            raise StopIteration
        self.remaining -= len(data)
        return data

    def _record_interruption(self):
        try:
            with transaction.atomic():
                for version_id in self.version_ids:
                    DocumentEvent.objects.get_or_create(
                        event_key=f'export-interrupted:{self.export_id}:{version_id}',
                        defaults={
                            'event_type': 'export_interrupted', 'version_id': version_id,
                            'payload': {'export_id': self.export_id, 'actor_id': self.user.pk,
                                'knowledge_base_id': self.knowledge_base_id,
                                'snapshot_bytes': self.size, 'bytes_yielded': self.size - self.remaining,
                                'delivery_interrupted': True, 'delivery_completed': False},
                            'status': DocumentEvent.Status.COMPLETED, 'completed_at': timezone.now(),
                        })
        except Exception:
            # Cleanup must still run when the database itself caused the stop.
            # Independent deployment logging is required for this failure path.
            logging.getLogger(__name__).error(
                'export_interruption_receipt_failed export_id=%s', self.export_id)

    def close(self, *, interrupted=False):
        with self.close_lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.source.close()
            finally:
                self.capacity.close()
                if interrupted or self.remaining > 0:
                    self._record_interruption()


class _AsyncExportStream:
    def __init__(self, stream):
        self.stream = stream

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            data = await sync_to_async(next, thread_sensitive=True)(self.stream, None)
        except BaseException:
            await sync_to_async(self.stream.close, thread_sensitive=True)(interrupted=True)
            raise
        if data is None:
            await sync_to_async(self.stream.close, thread_sensitive=True)()
            raise StopAsyncIteration
        return data

    def close(self):
        self.stream.close()


def _build_export(snapshot, versions, user, knowledge_base_id, bindings):
    total = 0
    used_names = set()
    max_bytes = _max_export_bytes()
    try:
        with zipfile.ZipFile(snapshot, 'w', compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6) as archive:
            for version in versions:
                if not _scope_is_current(user, knowledge_base_id, [version.pk], bindings):
                    raise PermissionError('Export authorization changed')
                member = _member_name(version, used_names)
                digest = hashlib.sha256()
                size = 0
                try:
                    source = object_path(version.object_key).open('rb')
                except (OSError, StorageError) as error:
                    raise ExportIntegrityError from error
                try:
                    with source, archive.open(member, 'w') as target:
                        while data := source.read(64 * 1024):
                            if not _scope_is_current(user, knowledge_base_id, [version.pk], bindings):
                                raise PermissionError('Export authorization changed')
                            size += len(data)
                            total += len(data)
                            if size > version.size or total > max_bytes:
                                raise ExportIntegrityError
                            digest.update(data)
                            target.write(data)
                except (OSError, StorageError) as error:
                    raise ExportIntegrityError from error
                if size != version.size or digest.hexdigest() != version.sha256:
                    raise ExportIntegrityError
        if snapshot.tell() > max_bytes:
            raise ExportIntegrityError
        if not _scope_is_current(
                user, knowledge_base_id, [version.pk for version in versions], bindings):
            raise PermissionError('Export authorization changed')
    except (OSError, zipfile.BadZipFile) as error:
        raise ExportIntegrityError from error
    return total


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@bind_read_view('export')
def export_versions(request):
    """Build a bounded ZIP from immutable versions and stream with rechecks."""
    payload = request.data if isinstance(request.data, dict) else {}
    try:
        knowledge_base_id = payload.get('knowledge_base_id')
        version_ids = payload.get('version_ids')
        if (type(knowledge_base_id) is not int or knowledge_base_id < 1
                or not isinstance(version_ids, list) or not version_ids
                or len(version_ids) > 100
                or any(type(value) is not int or value < 1 for value in version_ids)
                or len(set(version_ids)) != len(version_ids)):
            raise ValueError
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid export request'}, status=400)

    versions = list(exportable_versions(
        request.user, knowledge_base_id, version_ids).select_related('document'))
    if len(versions) != len(version_ids):
        return Response({'detail': 'Export unavailable'}, status=404)
    by_id = {version.pk: version for version in versions}
    versions = [by_id[version_id] for version_id in version_ids]
    bindings = {version.pk: (version.sha256, version.size, version.object_key,
                             version.document.name) for version in versions}
    if sum(int(version.size) for version in versions) > _max_export_bytes():
        return Response({'detail': 'Export too large'}, status=413)

    slots = EXPORT_SLOTS
    if not slots.acquire(blocking=False):
        return Response({'detail': 'Export capacity unavailable'}, status=429,
                        headers={'Retry-After': '1'})
    capacity = _ExportCapacity(slots)
    transferred = False
    snapshot = None
    try:
        snapshot = tempfile.TemporaryFile(dir=object_root())
        with VolumeWriteBudget(object_root(), _max_export_bytes() + 65536) as budget:
            _build_export(BudgetedWriter(snapshot, budget), versions, request.user, knowledge_base_id, bindings)
        if not _scope_is_current(request.user, knowledge_base_id, version_ids, bindings):
            snapshot.close()
            return Response({'detail': 'Export unavailable'}, status=404)
        size = snapshot.tell()
        with transaction.atomic():
            export_id = uuid.uuid4().hex
            for version in versions:
                DocumentEvent.objects.create(
                    event_key=f'export-snapshot:{export_id}:{version.pk}',
                    event_type='export_snapshot', version=version,
                    payload={'actor_id': request.user.pk, 'knowledge_base_id': knowledge_base_id,
                             'source_sha256': version.sha256, 'export_id': export_id,
                             'snapshot_bytes': size, 'delivery_completed': False},
                    status=DocumentEvent.Status.COMPLETED, completed_at=timezone.now())
        snapshot.seek(0)
        stream = _ExportStream(snapshot, request.user, knowledge_base_id, version_ids, size, bindings, capacity, export_id)
        if isinstance(getattr(request, '_request', request), ASGIRequest):
            stream = _AsyncExportStream(stream)
        response = StreamingHttpResponse(stream, content_type='application/zip')
        response['Content-Length'] = size
        response['Content-Disposition'] = content_disposition_header(
            True, f'knowledge-base-{knowledge_base_id}.zip')
        response['Cache-Control'] = 'no-store'
        response['X-Content-Type-Options'] = 'nosniff'
        transferred = True
        return response
    except DiskSpaceError as error:
        if snapshot is not None:
            snapshot.close()
        return Response({'code': str(error), 'detail': '导出写入空间暂不可用，请稍后重试。'},
                        status=503, headers={'Cache-Control': 'no-store', 'Retry-After': '30'})
    except PermissionError:
        if snapshot is not None:
            snapshot.close()
        return Response({'detail': 'Export unavailable'}, status=404)
    except ExportIntegrityError:
        if snapshot is not None:
            snapshot.close()
        return Response({'detail': 'Source integrity failure'}, status=409)
    except (OSError, StorageError):
        if snapshot is not None:
            snapshot.close()
        return Response({'detail': 'Export unavailable'}, status=503)
    except BaseException:
        if snapshot is not None:
            snapshot.close()
        raise
    finally:
        if not transferred:
            capacity.close()
