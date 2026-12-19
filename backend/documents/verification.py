"""Read bounded immutable object bytes without following links or executing them."""
import hashlib
import os
import stat
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.db.models import F, Q

from .models import UploadSession


def verified_upload_source():
    """Relational custody check for versions backed by a completed upload."""
    return (Q(source_upload__status=UploadSession.Status.FINISHED,
              source_upload__completed_version_id=F('pk'),
              source_upload__knowledge_base_id=F('document__knowledge_base_id'),
              source_upload__sha256=F('sha256'), source_upload__total_size=F('size'),
              source_upload__received_size=F('size'))
            & (Q(source_upload__document__isnull=True)
               | Q(source_upload__document_id=F('document_id'))))


def admitted_upload_source():
    """Use a historical positive scan or a current bound upload receipt."""
    return (Q(security_check__status='passed', security_check__source_sha256=F('sha256'))
            | (Q(security_check__isnull=True, source_upload__error_code='',
                 source_upload__security_status=UploadSession.SecurityStatus.NOT_PERFORMED)
               & verified_upload_source()))


def accepted_without_scan(version, upload):
    """Check the original receipt without making a scanner verdict."""
    return (upload is not None and upload.pk == version.source_upload_id
            and upload.status == UploadSession.Status.FINISHED
            and upload.security_status == UploadSession.SecurityStatus.NOT_PERFORMED
            and not upload.error_code
            and upload.completed_version_id == version.pk
            and upload.knowledge_base_id == version.document.knowledge_base_id
            and upload.document_id in (None, version.document_id)
            and upload.sha256 == version.sha256
            and upload.received_size == upload.total_size == version.size)


class ObjectVerificationError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _existing_object_root():
    if not settings.MCP_RAG_OBJECT_ROOT:
        raise ObjectVerificationError('invalid_path')
    root = Path(settings.MCP_RAG_OBJECT_ROOT).absolute()
    if '..' in root.parts:
        raise ObjectVerificationError('invalid_path')
    for directory in reversed((root, *root.parents)):
        if directory.is_symlink() or directory.is_junction():
            raise ObjectVerificationError('links_forbidden')
    return root


def _private_path(reference):
    if (not isinstance(reference, str) or not reference or len(reference) > 500
            or any(ord(character) < 32 for character in reference) or '\\' in reference or ':' in reference):
        raise ObjectVerificationError('invalid_path')
    parts = reference.split('/')
    if (any(part in {'', '.', '..'} or part.rstrip(' .') != part for part in parts)
            or str(PurePosixPath(reference)) != reference):
        raise ObjectVerificationError('invalid_path')
    path = _existing_object_root()
    for part in parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ObjectVerificationError('links_forbidden')
    return path


def _file_identity(info):
    # Preserve the Windows local identity projection; production secure
    # traversal and change-time comparison remain POSIX only.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode, info.st_nlink,
            info.st_ctime_ns if os.name != 'nt' else None)


def _open_private(path, reference):
    root = _existing_object_root()
    parts = reference.split('/')
    if path != root.joinpath(*parts):
        raise ObjectVerificationError('invalid_path')
    flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0))
    if (os.open not in os.supports_dir_fd
            or not all(hasattr(os, name) for name in ('O_DIRECTORY', 'O_NOFOLLOW'))):
        if not settings.LOCAL_MODE:
            raise ObjectVerificationError('secure_traversal_unavailable')
        return os.open(path, flags)
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)
    directory = os.open(root.anchor, directory_flags)
    try:
        # Start at the filesystem anchor so configured-root ancestors receive
        # the same no-follow protection as object members.
        for part in (*root.parts[1:], *parts[:-1]):
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        return os.open(parts[-1], flags, dir_fd=directory)
    finally:
        os.close(directory)


def verify_private_object(reference, expected_sha256, *, max_bytes, expected_size=None):
    if (not isinstance(expected_sha256, str) or len(expected_sha256) != 64
            or any(character not in '0123456789abcdef' for character in expected_sha256.lower())
            or type(max_bytes) is not int or max_bytes < 1
            or expected_size is not None and (type(expected_size) is not int or not 0 < expected_size <= max_bytes)):
        raise ObjectVerificationError('invalid_expectation')
    try:
        path = _private_path(reference)
        with os.fdopen(_open_private(path, reference), 'rb') as source:
            before = os.fstat(source.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                    or not 0 < before.st_size <= max_bytes):
                raise ObjectVerificationError('invalid_type_or_size')
            if expected_size is not None and before.st_size != expected_size:
                raise ObjectVerificationError('size_mismatch')
            digest = hashlib.sha256()
            size = 0
            for block in iter(lambda: source.read(1024 * 1024), b''):
                size += len(block)
                if size > max_bytes:
                    raise ObjectVerificationError('size_budget_exceeded')
                digest.update(block)
            after = os.fstat(source.fileno())
        with os.fdopen(_open_private(_private_path(reference), reference), 'rb') as current_source:
            current = os.fstat(current_source.fileno())
        if (_file_identity(before) != _file_identity(after) or _file_identity(after) != _file_identity(current)
                or size != before.st_size or digest.hexdigest() != expected_sha256.lower()):
            raise ObjectVerificationError('bytes_changed_or_hash_mismatched')
        return {'sha256': digest.hexdigest(), 'size': size}
    except OSError:
        raise ObjectVerificationError('object_unavailable') from None
