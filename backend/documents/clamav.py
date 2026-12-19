"""Bounded local clamd INSTREAM adapter; no file paths are sent to the daemon."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
import re
import socket
import stat
import struct
import sys
import json
import tempfile
from pathlib import Path
from threading import local
from time import monotonic

from django.conf import settings


_CHUNK_BYTES = 64 * 1024
_MAX_RESPONSE_BYTES = 2048
_MAX_RULE_AGE_SECONDS = 72 * 60 * 60


class ScannerFileError(RuntimeError):
    """A specific file condition, distinct from scanner transport availability."""


def _remaining(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise RuntimeError('malware_scanner_unavailable')
    return remaining


def _connect(socket_path, deadline):
    before = os.stat(socket_path, follow_symlinks=False)
    if not stat.S_ISSOCK(before.st_mode) or stat.S_IMODE(before.st_mode) & 0o007:
        raise RuntimeError('malware_scanner_unavailable')
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(_remaining(deadline))
        connection.connect(socket_path)
        after = os.stat(socket_path, follow_symlinks=False)
        if ((before.st_dev, before.st_ino, before.st_mode, before.st_uid, before.st_gid)
                != (after.st_dev, after.st_ino, after.st_mode, after.st_uid, after.st_gid)):
            raise RuntimeError('malware_scanner_unavailable')
        return connection
    except BaseException:
        connection.close()
        raise


def _send(connection, data, deadline):
    connection.settimeout(_remaining(deadline))
    connection.sendall(data)
    _remaining(deadline)


def _reply(connection, deadline):
    result = bytearray()
    while len(result) <= _MAX_RESPONSE_BYTES:
        connection.settimeout(_remaining(deadline))
        chunk = connection.recv(min(4096, _MAX_RESPONSE_BYTES + 1 - len(result)))
        _remaining(deadline)
        if not chunk:
            raise RuntimeError('malware_scanner_unavailable')
        result.extend(chunk)
        if len(result) > _MAX_RESPONSE_BYTES:
            break
        if b'\x00' in result:
            if result[-1:] != b'\x00' or result.count(b'\x00') != 1:
                break
            # These are single commands, not IDSESSION: reject extra replies.
            connection.settimeout(_remaining(deadline))
            trailing = connection.recv(1)
            _remaining(deadline)
            if trailing:
                break
            return bytes(result[:-1])
    raise RuntimeError('malware_scanner_unavailable')


def _version(socket_path, deadline):
    with _connect(socket_path, deadline) as connection:
        _send(connection, b'zVERSION\x00', deadline)
        raw = _reply(connection, deadline)
    version = raw.decode('ascii')
    parts = version.split('/')
    if (not 0 < len(version) <= 128 or version != version.strip()
            or any(ord(character) < 32 or ord(character) == 127 for character in version)
            or len(parts) != 3 or not re.fullmatch(r'ClamAV [A-Za-z0-9][A-Za-z0-9._+-]{0,63}', parts[0])
            or not re.fullmatch(r'[1-9][0-9]{0,11}', parts[1])):
        raise RuntimeError('malware_scanner_unavailable')
    # The deployment must run clamd with TZ=UTC; VERSION's ctime has no offset.
    rule_time = datetime.strptime(parts[2], '%a %b %d %H:%M:%S %Y').replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - rule_time).total_seconds()
    if not -300 <= age <= _MAX_RULE_AGE_SECONDS:
        raise RuntimeError('malware_scanner_unavailable')
    return version


def _file_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _source_digest(source, max_bytes, deadline, connection=None):
    source.seek(0)
    digest = hashlib.sha256()
    size = 0
    while True:
        _remaining(deadline)
        chunk = source.read(_CHUNK_BYTES)
        _remaining(deadline)
        if not chunk:
            return size, digest.digest()
        size += len(chunk)
        if size > max_bytes:
            raise RuntimeError('malware_scanner_unavailable')
        digest.update(chunk)
        if connection is not None:
            _send(connection, struct.pack('!I', len(chunk)) + chunk, deadline)


def _scan_result(reply):
    if reply == b'stream: OK':
        return True
    match = re.fullmatch(rb'stream: ([A-Za-z0-9][A-Za-z0-9._-]{0,127}) FOUND', reply)
    if match is not None and match[1].startswith(b'Heuristics.Encrypted.PDF'):
        raise ScannerFileError('pdf_encrypted')
    if match is not None and match[1].startswith(b'Heuristics.Broken'):
        raise ScannerFileError('pdf_invalid')
    if match is None or match[1].startswith((b'Heuristics.Limits.', b'Heuristics.Encrypted')):
        raise RuntimeError('malware_scanner_unavailable')
    return False


@dataclass
class _ScanEvidence:
    socket_path: str
    max_bytes: int
    deadline: float
    signature: str
    completed: bool = False


class ClamdScanner:
    """751 callable seam: live rule evidence and scanning share one thread deadline."""

    def __init__(self):
        self._local = local()

    def _prepare(self):
        socket_path = getattr(settings, 'MCP_RAG_CLAMD_SOCKET_PATH', '')
        timeout = getattr(settings, 'MCP_RAG_CLAMD_TIMEOUT_SECONDS', None)
        max_bytes = getattr(settings, 'MCP_RAG_CLAMD_MAX_STREAM_BYTES', None)
        upload_bytes = getattr(settings, 'MCP_RAG_MAX_UPLOAD_BYTES', None)
        if (os.name != 'posix' or not hasattr(socket, 'AF_UNIX')
                or not isinstance(socket_path, str) or not socket_path.startswith('/')
                or not 0 < len(os.fsencode(socket_path)) <= 107
                or any(ord(character) < 32 or ord(character) == 127 for character in socket_path)
                or type(timeout) is not int or not 1 <= timeout <= 300
                or type(max_bytes) is not int or not 1 <= max_bytes < 2**31
                or type(upload_bytes) is not int or upload_bytes < 1):
            raise RuntimeError('malware_scanner_unavailable')
        deadline = monotonic() + timeout
        evidence = _ScanEvidence(socket_path, min(max_bytes, upload_bytes), deadline,
                                 _version(socket_path, deadline))
        self._local.evidence = evidence
        return evidence

    @property
    def signature_version(self):
        try:
            evidence = getattr(self._local, 'evidence', None)
            if evidence is not None and evidence.completed:
                self._local.evidence = None
                _remaining(evidence.deadline)
                return evidence.signature
            return self._prepare().signature
        except Exception:
            self._local.evidence = None
            raise RuntimeError('malware_scanner_unavailable') from None

    def _scan_path(self, path, evidence):
        _remaining(evidence.deadline)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), 'rb') as source:
            original = os.fstat(source.fileno())
            if not stat.S_ISREG(original.st_mode) or not 0 < original.st_size <= evidence.max_bytes:
                raise RuntimeError('malware_scanner_unavailable')
            identity = _file_identity(original)
            if _file_identity(os.stat(path, follow_symlinks=False)) != identity:
                raise RuntimeError('malware_scanner_unavailable')
            before = _source_digest(source, evidence.max_bytes, evidence.deadline)
            if before[0] != original.st_size or _file_identity(os.fstat(source.fileno())) != identity:
                raise RuntimeError('malware_scanner_unavailable')
            if _version(evidence.socket_path, evidence.deadline) != evidence.signature:
                raise RuntimeError('malware_scanner_unavailable')
            condition = None
            with _connect(evidence.socket_path, evidence.deadline) as connection:
                _send(connection, b'zINSTREAM\x00', evidence.deadline)
                streamed = _source_digest(source, evidence.max_bytes, evidence.deadline, connection)
                if streamed != before:
                    raise RuntimeError('malware_scanner_unavailable')
                _send(connection, struct.pack('!I', 0), evidence.deadline)
                try:
                    clean = _scan_result(_reply(connection, evidence.deadline))
                except ScannerFileError as error:
                    condition = error
                    clean = False
            if (_source_digest(source, evidence.max_bytes, evidence.deadline) != before
                    or _file_identity(os.fstat(source.fileno())) != identity
                    or _file_identity(os.stat(path, follow_symlinks=False)) != identity
                    or _version(evidence.socket_path, evidence.deadline) != evidence.signature):
                raise RuntimeError('malware_scanner_unavailable')
            if condition is not None:
                raise condition
        return clean

    def _scan_readable_pdf(self, path, evidence, *, require_navigation_repair=False):
        """Empty-password PDFs are decoded in the bounded existing child then fully scanned."""
        from ingestion.sandbox import run_bounded_command
        from operations.disk_space import VolumeWriteBudget
        path = Path(path)
        original = _file_identity(path.stat(follow_symlinks=False))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        safe = {key: getattr(settings, key) for key in (
            'MCP_RAG_MAX_ARCHIVE_ENTRIES', 'MCP_RAG_MAX_ARCHIVE_EXPANDED_BYTES', 'MCP_RAG_MAX_ARCHIVE_RATIO',
            'MCP_RAG_MAX_PDF_PAGES', 'MCP_RAG_MAX_PDF_PIXELS', 'MCP_RAG_DISK_FREE_FLOOR_BYTES')}
        with tempfile.TemporaryDirectory(prefix='pdf-scan-', dir=path.parent) as directory, \
                VolumeWriteBudget(path.parent, evidence.max_bytes * 2 + 1024 * 1024) as budget:
            root = Path(directory) / 'plain'
            result = run_bounded_command(
                [sys.executable, '-I', str(Path(__file__).resolve().parents[1] / 'ingestion/pdf_input.py'),
                 json.dumps({'settings': safe, 'require_navigation_repair': require_navigation_repair},
                            separators=(',', ':'))],
                input_path=path, output_dir=root,
                limits={'wall_seconds': max(1, int(_remaining(evidence.deadline))),
                        'output_bytes': evidence.max_bytes * 2}, space_budget=budget)
            if result.returncode or result.cancelled or result.timed_out or result.output_limited:
                try:
                    code = json.loads(result.stdout).get('error_code')
                except (ValueError, TypeError, AttributeError):
                    code = None
                raise ScannerFileError(code if code in {
                    'pdf_encrypted', 'pdf_invalid', 'pdf_risk_inspection_incomplete',
                    'pdf_active_content', 'pdf_page_limit', 'pdf_pixel_limit'} else 'pdf_invalid')
            try:
                manifest = json.loads(result.stdout)
                parts = manifest['parts']
                if manifest['schema'] != 'mineru-parts/v1' or not 1 <= len(parts) <= 2:
                    raise ValueError
                for number, part in enumerate(parts, 1):
                    derived = root / f'part-{number:04d}.pdf'
                    if (derived.is_symlink() or not derived.is_file() or derived.stat().st_nlink != 1
                            or derived.stat().st_size != part['size']
                            or hashlib.sha256(derived.read_bytes()).hexdigest() != part['sha256']):
                        raise ValueError
                    if not self._scan_path(derived, evidence):
                        return False
            except (KeyError, TypeError, ValueError):
                raise ScannerFileError('pdf_invalid') from None
        if (_file_identity(path.stat(follow_symlinks=False)) != original
                or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise RuntimeError('malware_scanner_unavailable')
        return True

    def __call__(self, path):
        try:
            evidence = getattr(self._local, 'evidence', None)
            if evidence is None or evidence.completed:
                evidence = self._prepare()
            try:
                clean = self._scan_path(path, evidence)
            except ScannerFileError as error:
                if str(error) not in {'pdf_encrypted', 'pdf_invalid'}:
                    raise
                clean = self._scan_readable_pdf(path, evidence,
                    require_navigation_repair=str(error) == 'pdf_invalid')
            _remaining(evidence.deadline)
            evidence.completed = True
            if not clean:
                self._local.evidence = None
            return clean
        except ScannerFileError:
            self._local.evidence = None
            raise
        except Exception:
            self._local.evidence = None
            # Never include daemon text, object paths or content in an error.
            raise RuntimeError('malware_scanner_unavailable') from None


scanner = ClamdScanner()
