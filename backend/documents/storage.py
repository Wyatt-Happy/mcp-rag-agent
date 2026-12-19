"""Private filesystem object adapter used by local tests and mounted storage."""
from __future__ import annotations

import hashlib
import codecs
import logging
import os
import zipfile
from pathlib import Path, PurePosixPath

from django.conf import settings
from operations.disk_space import VolumeWriteBudget


class StorageError(Exception):
    pass


def object_root() -> Path:
    root = Path(settings.MCP_RAG_OBJECT_ROOT).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def object_path(key: str) -> Path:
    if not isinstance(key, str) or not key or '\\' in key:
        raise StorageError('Invalid object key')
    relative = PurePosixPath(key)
    if relative.is_absolute() or '..' in relative.parts:
        raise StorageError('Invalid object key')
    path = object_root().joinpath(*relative.parts).resolve()
    if not path.is_relative_to(object_root()):
        raise StorageError('Invalid object key')
    return path


def append_bytes(key: str, offset: int, data: bytes) -> int:
    if type(offset) is not int or offset < 0 or not isinstance(data, bytes) or not data:
        raise StorageError('Invalid object append')
    path = object_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with VolumeWriteBudget(path.parent, len(data)) as budget:
        if not path.exists():
            if offset:
                raise StorageError('Object offset mismatch')
            path.touch(exist_ok=False)
        size = path.stat().st_size
        if offset < size:
            if offset + len(data) > size:
                raise StorageError('Overlapping object append')
            with path.open('rb') as source:
                source.seek(offset)
                if source.read(len(data)) != data:
                    raise StorageError('Object replay mismatch')
            return size
        if offset != size:
            raise StorageError('Object offset mismatch')
        with path.open('ab') as target:
            try:
                budget.write(target, data)
                os.fsync(target.fileno())
            except BaseException:
                target.truncate(size)
                raise
    return offset + len(data)


def truncate(key: str, size: int) -> None:
    path = object_path(key)
    if path.exists():
        with path.open('r+b') as target:
            target.truncate(size)


def delete(key: str) -> None:
    object_path(key).unlink(missing_ok=True)


def object_size(key: str) -> int:
    path = object_path(key)
    return path.stat().st_size if path.exists() else 0


def sha256(key: str) -> str:
    digest = hashlib.sha256()
    with object_path(key).open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def source_fingerprint(key: str, total_size: int) -> str:
    digest = hashlib.sha256(f'mcp-rag-upload-v1\n{total_size}\n1048576\n'.encode())
    with object_path(key).open('rb') as source:
        for chunk in iter(lambda: source.read(1048576), b''):
            digest.update(hashlib.sha256(chunk).hexdigest().encode() + b'\n')
    return 'sha256-parts-v1:' + digest.hexdigest()


def copy_object(source_key: str, target_key: str) -> bool:
    source = object_path(source_key)
    target = object_path(target_key)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with VolumeWriteBudget(target.parent, max(1, source.stat().st_size)) as budget:
            writer = target.open('xb')
            try:
                with source.open('rb') as reader:
                    while data := reader.read(65536):
                        budget.write(writer, data)
                    os.fsync(writer.fileno())
                writer.close()
            except BaseException:
                # close/flush may itself fail. Preserve the primary failure,
                # and still attempt cleanup of only our exclusively-created
                # target, including a failure on the normal close path.
                try:
                    writer.close()
                except OSError:
                    logging.getLogger(__name__).error('object_copy_close_failed')
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    logging.getLogger(__name__).error('object_copy_cleanup_failed')
                raise
        return True
    except FileExistsError:
        return False


def validate_object(key: str, name: str, content_type='') -> None:
    path = object_path(key)
    suffix = Path(name).suffix.lower()
    allowed = {'.pdf', '.docx', '.doc', '.xlsx', '.xls', '.txt', '.md'}
    if suffix not in allowed or not path.is_file():
        raise StorageError('Unsupported upload format')
    if not isinstance(content_type, str):
        raise StorageError('Invalid content type')
    expected_types = {
        '.pdf': {'application/pdf'},
        '.docx': {'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'application/zip'},
        '.doc': {'application/msword'},
        '.xlsx': {'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'application/zip'},
        '.xls': {'application/vnd.ms-excel'},
        '.txt': {'text/plain'},
        '.md': {'text/markdown', 'text/plain'},
    }
    if (content_type and content_type != 'application/octet-stream'
            and content_type.split(';', 1)[0].strip().lower() not in expected_types[suffix]):
        raise StorageError('Declared content type does not match extension')
    with path.open('rb') as source:
        header = source.read(16)
    if suffix == '.pdf' and not header.startswith(b'%PDF-'):
        raise StorageError('PDF signature mismatch')
    if suffix in {'.doc', '.xls'} and not header.startswith(
            b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
        raise StorageError('Office signature mismatch')
    if suffix in {'.txt', '.md'}:
        decoder = codecs.getincrementaldecoder('utf-8')('strict')
        try:
            with path.open('rb') as source:
                for block in iter(lambda: source.read(1024 * 1024), b''):
                    if b'\x00' in block:
                        raise StorageError('Text contains binary data')
                    decoder.decode(block)
                decoder.decode(b'', final=True)
        except UnicodeDecodeError as error:
            raise StorageError('Text is not UTF-8') from error
        return
    if suffix not in {'.docx', '.xlsx'}:
        return
    try:
        with zipfile.ZipFile(path) as archive:
            from ingestion.safety import enforce_archive_budget, ArchiveSafetyError
            entries = archive.infolist()
            if not entries:
                raise StorageError('Unsafe Office archive')
            try:
                enforce_archive_budget(archive)
            except ArchiveSafetyError as error:
                raise StorageError(str(error)) from error
            names = set()
            for entry in entries:
                names.add(entry.filename.replace('\\', '/'))
            prefix = 'word/' if suffix == '.docx' else 'xl/'
            if '[Content_Types].xml' not in names or not any(
                    item.startswith(prefix) for item in names):
                raise StorageError('Office package type mismatch')
    except (OSError, zipfile.BadZipFile) as error:
        raise StorageError('Invalid Office archive') from error
