"""重新鉴权的不可变原文快照下载，不暴露存储路径。"""
import hashlib
import tempfile
from wsgiref.util import FileWrapper

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.handlers.asgi import ASGIRequest
from django.http import StreamingHttpResponse
from django.utils.http import content_disposition_header
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from knowledge_bases.services import visible_to
from .models import DocumentVersion
from .storage import object_path, object_root, StorageError
from .read_binding import bind_document_reads, bind_read_view


def downloadable_versions(user):
    return DocumentVersion.objects.filter(status=DocumentVersion.Status.SEARCHABLE, deletion_request__isnull=True,
        document__knowledge_base_id__in=visible_to(user, 'download').values('pk'))


class _DownloadStream(FileWrapper):
    def __init__(self, source, user, version_id):
        super().__init__(source, blksize=64 * 1024)
        self.user = user
        self.version_id = version_id

    def __next__(self):
        try:
            with bind_document_reads(self.user, 'download'):
                if not downloadable_versions(self.user).filter(pk=self.version_id).exists():
                    raise StopIteration
            return super().__next__()
        except BaseException:
            self.close()
            raise


class _AsyncDownloadStream:
    def __init__(self, stream):
        self.stream = stream

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            data = await sync_to_async(next, thread_sensitive=True)(self.stream, None)
        except BaseException:
            self.close()
            raise
        if data is None:
            self.close()
            raise StopAsyncIteration
        return data

    def close(self):
        self.stream.close()


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@bind_read_view('download')
def download_version(request, pk):
    version = downloadable_versions(request.user).select_related('document').filter(pk=pk).first()
    if version is None:
        return Response({'detail': 'Version not found'}, status=404)
    snapshot = None
    try:
        snapshot = tempfile.TemporaryFile(dir=object_root())
        digest = hashlib.sha256()
        size = 0
        with object_path(version.object_key).open('rb') as source:
            while data := source.read(64 * 1024):
                size += len(data)
                if size > version.size or size > settings.MCP_RAG_MAX_UPLOAD_BYTES:
                    raise ValueError('Source integrity failure')
                digest.update(data)
                snapshot.write(data)
        if size != version.size or digest.hexdigest() != version.sha256:
            raise ValueError('Source integrity failure')
        if not downloadable_versions(request.user).filter(pk=pk).exists():
            snapshot.close()
            return Response({'detail': 'Version not found'}, status=404)
        snapshot.seek(0)
        stream = _DownloadStream(snapshot, request.user, pk)
        if isinstance(getattr(request, '_request', request), ASGIRequest):
            stream = _AsyncDownloadStream(stream)
        response = StreamingHttpResponse(stream, content_type='application/octet-stream')
        response['Content-Length'] = size
        response['Content-Disposition'] = content_disposition_header(True, version.document.name)
        response['Cache-Control'] = 'no-store'
        response['X-Content-Type-Options'] = 'nosniff'
        return response
    except (OSError, StorageError, ValueError) as error:
        if snapshot is not None:
            snapshot.close()
        return Response({'detail': 'Source integrity failure' if isinstance(error, ValueError)
                         else 'Download unavailable'}, status=409 if isinstance(error, ValueError) else 503)
    except BaseException:
        if snapshot is not None:
            snapshot.close()
        raise
