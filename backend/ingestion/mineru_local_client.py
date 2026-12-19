"""Bounded client for the loopback MinerU 4.3.0 Tasks API."""

from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from ipaddress import ip_address
from io import BytesIO
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryFile
import time
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZlibError

from operations.disk_space import DiskSpaceError, VolumeWriteBudget
from .mineru_client import MineruClient
from .mineru_local_result import LOCAL_RESULT_MEMBER


LOCAL_RECEIPT = re.compile(r'localv1_(job_[0-9a-f]{24})_(file-[0-9a-f]{24})')
FILE_STATES = {'waiting-file', 'pending', 'running', 'completed', 'failed', 'canceled'}
INPUT_NAME = 'input.pdf'
POLL_SECONDS = 1.0
IO_BYTES = 1024 * 1024
JSON_BYTES = 64 * 1024
RESULT_BYTES = 64 * 1024 * 1024
TRANSFER_BYTES = 512 * 1024 * 1024
RETRYABLE = {'mineru_network_error', 'mineru_queue_full', 'mineru_rate_limited'}
ADMISSION_DELAYS = (3, 8, 16, 30)


class MissingLocalTask(ValueError):
    """Only a lookup of the task itself can establish that it disappeared."""
    def __init__(self, task_id, file_id):
        self.receipt = f'localv1_{task_id}_{file_id}'
        super().__init__('mineru_local_task_lost')


class LocalMineruClient:
    def __init__(self, *, endpoint, token=None, timeout_seconds=240,
                 max_result_bytes=RESULT_BYTES, space_budget=None):
        try:
            url = urlsplit(endpoint)
            host = ip_address(url.hostname)
            port = url.port
            if (not host.is_loopback or not port or url.scheme != 'http'
                    or url.username is not None or url.path not in ('', '/')
                    or url.query or url.fragment):
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError('mineru_configuration_invalid') from None
        self.host, self.port = str(host), port
        host_header = self.host if host.version == 4 else f'[{self.host}]'
        self.endpoint = f'http://{host_header}:{port}'
        if token is None:
            try:
                with Path(os.environ['MCP_RAG_MINERU_LOCAL_API_KEY_FILE']).open(encoding='ascii') as secret:
                    token = secret.read(8193).strip()
            except (KeyError, OSError, UnicodeError):
                raise ValueError('mineru_not_configured') from None
        self._token = MineruClient._read_token(token)
        if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds)
                or timeout_seconds <= 0 or type(max_result_bytes) is not int or max_result_bytes <= 0):
            raise ValueError('mineru_configuration_invalid')
        self.timeout_seconds = timeout_seconds
        self.max_result_bytes = max_result_bytes
        self.space_budget = space_budget

    def _check(self):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('mineru_timeout')
        if self.space_budget is not None:
            self.space_budget.check()
        try:
            permitted = self._allowed()
        except DiskSpaceError:
            raise
        except Exception:
            raise ValueError('mineru_cancelled') from None
        if permitted is not True:
            raise ValueError('mineru_cancelled')
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('mineru_timeout')
        return min(5.0, remaining)

    @staticmethod
    def _http_error(status, *, creation=False):
        if status in (401, 403):
            return 'mineru_local_auth_failed' if creation else 'mineru_auth_failed'
        if status == 429:
            return 'mineru_rate_limited'
        if status == 503:
            return 'mineru_local_unavailable' if creation else 'mineru_queue_full'
        if not creation and status in (500, 502, 504):
            return 'mineru_network_error'
        if not creation and status in (404, 410):
            return 'mineru_local_task_lost'
        if status == 413:
            return 'mineru_file_too_large'
        if status in (400, 415):
            return 'mineru_request_invalid'
        if status == 409:
            return 'mineru_upload_incomplete'
        return 'mineru_local_submit_unknown' if creation else 'mineru_http_error'

    def _compact_result(self, stream):
        return self.compact_result(stream, max_result_bytes=self.max_result_bytes, check=self._check)

    @staticmethod
    def compact_result(stream, *, max_result_bytes, check):
        """Project only the validated member without loading credentials or contacting MinerU."""
        # The outer client never extracts files or decodes provider JSON. The
        # original sandbox still validates the exact MiddleJson and page mapping.
        from .mineru_result import _checked_members
        try:
            if stream.read(4) != b'PK\x03\x04':
                raise ValueError('mineru_result_invalid')
            with ZipFile(stream) as archive:
                members = _checked_members(archive)
                member = members.get(LOCAL_RESULT_MEMBER)
                if (not member or not member.file_size or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                        or any(PurePosixPath(name).name == 'content_list.json'
                               or name.endswith('_content_list.json') for name in members)):
                    raise ValueError('mineru_content_schema_unsupported')
                if member.file_size > max_result_bytes:
                    raise ValueError('mineru_result_too_large')
                output = BytesIO()
                with archive.open(member) as source, ZipFile(output, 'w') as result, \
                        result.open(LOCAL_RESULT_MEMBER, 'w') as target:
                    while True:
                        check()
                        block = source.read(IO_BYTES)
                        if not block:
                            break
                        target.write(block)
                    if source.tell() != member.file_size:
                        raise ValueError('mineru_result_invalid')
                if output.tell() > max_result_bytes:
                    raise ValueError('mineru_result_too_large')
                return output.getvalue()
        except (BadZipFile, EOFError, ZlibError, NotImplementedError, UnicodeError):
            raise ValueError('mineru_result_invalid') from None

    def _stream_result(self, response, length, directory):
        if length is not None and length > TRANSFER_BYTES:
            raise ValueError('mineru_result_too_large')
        # Parallel requests have independent leases. Never charge a shared
        # parser budget concurrently, or retain JPEGs in the result list.
        with VolumeWriteBudget(directory, length or TRANSFER_BYTES) as budget, \
                TemporaryFile(dir=directory) as stream:
            received = 0
            while True:
                self._check()
                block = response.read1(min(IO_BYTES, TRANSFER_BYTES - received + 1))
                if not block:
                    break
                received += len(block)
                if received > TRANSFER_BYTES:
                    raise ValueError('mineru_result_too_large')
                if length is not None and received > length:
                    raise ValueError('mineru_network_error')
                budget.write(stream, block)
            if length is not None and received != length:
                raise ValueError('mineru_network_error')
            self._check()
            stream.seek(0)
            if received <= self.max_result_bytes:
                return stream.read(received)
            return self._compact_result(stream)

    def _request(self, method, path, expected, *, body=None, headers=None, limit=JSON_BYTES,
                 creation=False, binary=False, result_directory=None):
        request_headers = {'Authorization': f'Bearer {self._token}', **(headers or {})}
        conn = HTTPConnection(self.host, self.port, timeout=self._check())
        connected = False
        try:
            conn.connect()
            connected = True
            self._check()
            conn.request(method, path, body=body, headers=request_headers)
            with conn.getresponse() as response:
                if response.status != expected:
                    if method == 'PUT' and response.status == 400:
                        envelope = self._json(response.read(JSON_BYTES + 1))
                        error = envelope.get('error')
                        if isinstance(error, dict) and error.get('code') == 'upload_interrupted':
                            raise ValueError('mineru_upload_incomplete')
                    raise ValueError(self._http_error(response.status, creation=creation))
                length = response.getheader('Content-Length')
                if length is not None:
                    if not length.isascii() or not length.isdecimal() or len(length) > 16:
                        raise ValueError('mineru_response_invalid')
                    length = int(length)
                if (binary and result_directory is not None and limit == RESULT_BYTES
                        and (length is None or length > limit)):
                    return self._stream_result(response, length, result_directory)
                data = bytearray()
                too_large = 'mineru_result_too_large' if binary else 'mineru_response_invalid'
                if length is not None and length > limit:
                    raise ValueError(too_large)
                while True:
                    # A create receipt is needed for cleanup if authorization changes in flight.
                    if not creation:
                        self._check()
                    block = response.read1(min(IO_BYTES, limit - len(data) + 1))
                    if not block:
                        break
                    data.extend(block)
                    if len(data) > limit:
                        raise ValueError(too_large)
                if length is not None and length != len(data):
                    raise ValueError('mineru_network_error')
                return data
        except (OSError, HTTPException):
            if creation:
                code = 'mineru_local_submit_unknown' if connected else 'mineru_local_unavailable'
            else:
                code = 'mineru_network_error'
            raise ValueError(code) from None
        finally:
            conn.close()

    @staticmethod
    def _json(raw):
        try:
            value = json.loads(raw) if len(raw) <= JSON_BYTES else None
        except (ValueError, UnicodeError, RecursionError):
            value = None
        if not isinstance(value, dict):
            raise ValueError('mineru_response_invalid')
        return value

    @staticmethod
    def _file(response, task_id, file_id=None):
        files = response.get('files')
        if (response.get('task_id') != task_id or not isinstance(files, list) or len(files) != 1
                or not isinstance(files[0], dict) or files[0].get('file_name') != INPUT_NAME
                or type(files[0].get('status')) is not str or files[0]['status'] not in FILE_STATES
                or file_id is not None and files[0].get('file_id') != file_id):
            raise ValueError('mineru_response_invalid')
        return files[0]

    def _chunks(self, source, size):
        remaining = size
        try:
            source.seek(0)
            while remaining:
                self._check()
                block = source.read(min(IO_BYTES, remaining))
                if not block:
                    raise ValueError('mineru_source_changed')
                remaining -= len(block)
                yield block
            if source.read(1):
                raise ValueError('mineru_source_changed')
        except OSError:
            raise ValueError('mineru_source_unavailable') from None

    def _create(self, source, size):
        digest = sha256()
        for block in self._chunks(source, size):
            digest.update(block)
        manifest = {'files': [{'file_name': INPUT_NAME, 'bytes': size, 'sha256sum': digest.hexdigest()}],
                    'tier': 'standard', 'ocr_mode': 'ocr', 'page_range': '', 'output_formats': ['default']}
        try:
            delays = iter(ADMISSION_DELAYS)
            while True:
                try:
                    response = self._json(self._request('POST', '/v1/tasks', 202, creation=True,
                        body=json.dumps(manifest).encode('utf-8'), headers={'Content-Type': 'application/json'}))
                    break
                except ValueError as error:
                    # Retry explicit refusal or failure to connect. A lost
                    # response to POST must never cause another submission.
                    if str(error) not in {'mineru_local_unavailable', 'mineru_rate_limited'}:
                        raise
                    delay = next(delays, None)
                    if delay is None or time.monotonic() + delay >= self._deadline:
                        raise ValueError('mineru_local_unavailable') from None
                    until = time.monotonic() + delay
                    while (remaining := until - time.monotonic()) > 0:
                        time.sleep(min(remaining, self._check(), 1.0))
            task_id = response.get('task_id')
            file = self._file(response, task_id)
            receipt = f'localv1_{task_id}_{file.get("file_id")}'
            if LOCAL_RECEIPT.fullmatch(receipt) is None:
                raise ValueError('mineru_response_invalid')
            return receipt, file
        except ValueError as error:
            if str(error) in {'mineru_response_invalid', 'mineru_network_error'}:
                raise ValueError('mineru_local_submit_unknown') from None
            raise

    def _upload(self, source, size, task_id, file_id, link):
        path = f'/v1/tasks/{task_id}/uploads/{file_id}'
        if not isinstance(link, dict) or link.get('url') != self.endpoint + path:
            raise ValueError('mineru_response_invalid')
        headers = link.get('headers')
        if headers not in ({}, {'Content-Type': 'application/octet-stream'}):
            raise ValueError('mineru_response_invalid')
        try:
            response = self._json(self._request('PUT', path, 200, body=self._chunks(source, size), headers={
                'Content-Type': 'application/octet-stream', 'Content-Length': str(size)}))
        except ValueError as error:
            if str(error) == 'mineru_response_invalid':
                raise ValueError('mineru_upload_incomplete') from None
            raise
        if response.get('task_id') != task_id or response.get('file_id') != file_id:
            raise ValueError('mineru_upload_incomplete')

    def _poll(self, source, size, task_id, file_id, file):
        path = f'/v1/tasks/{task_id}'
        upload_attempts = 0
        uploaded = False
        while True:
            self._check()
            if file is None:
                try:
                    file = self._file(self._json(self._request('GET', path, 200)), task_id, file_id)
                except ValueError as error:
                    if str(error) == 'mineru_local_task_lost':
                        raise MissingLocalTask(task_id, file_id) from None
                    if str(error) not in RETRYABLE:
                        raise
                    time.sleep(min(POLL_SECONDS, self._check()))
                    continue
            status = file['status']
            if status == 'completed':
                try:
                    return self._result(file, file_id, size, Path(source.name).parent)
                except ValueError as error:
                    if str(error) not in RETRYABLE:
                        raise
                    file = None
                    time.sleep(min(POLL_SECONDS, self._check()))
                    continue
            if status == 'canceled':
                # The caller is still authorized here. The local service can cancel on shutdown.
                raise ValueError('mineru_local_task_lost')
            if status == 'failed':
                error = file.get('error')
                code = error.get('code') if isinstance(error, dict) else None
                if code in ('worker_restarted', 'engine_dead', 'upload_expired'):
                    raise MissingLocalTask(task_id, file_id)
                raise ValueError({
                    'task_timeout': 'mineru_timeout',
                    'upload_size_mismatch': 'mineru_source_changed', 'file_hash_mismatch': 'mineru_source_changed',
                    'result_packaging_failed': 'mineru_result_invalid',
                }.get(code, 'mineru_remote_failed') if isinstance(code, str) else 'mineru_remote_failed')
            if status == 'waiting-file' and file.get('upload') is not None and not uploaded:
                if upload_attempts >= 3:
                    raise ValueError('mineru_upload_incomplete')
                upload_attempts += 1
                try:
                    self._upload(source, size, task_id, file_id, file['upload'])
                    uploaded = True
                except ValueError as error:
                    if str(error) not in RETRYABLE | {'mineru_upload_incomplete', 'mineru_local_task_lost'}:
                        raise
                # Poll before any replay: the previous PUT may already have been accepted.
                file = None
                continue
            file = None
            time.sleep(min(POLL_SECONDS, self._check()))

    def _result(self, file, file_id, size, directory):
        path = f'/v1/files/{file_id}/content'
        info = file.get('parse')
        if (file.get('result_url') != self.endpoint + path or file.get('bytes', size) != size
                or not isinstance(info, dict) or info.get('tier') != 'standard'
                or info.get('parser_version') != '4.3.0'):
            raise ValueError('mineru_response_invalid')
        data = self._request('GET', path, 200, limit=self.max_result_bytes, binary=True,
                             result_directory=directory)
        if not data.startswith(b'PK\x03\x04'):
            raise ValueError('mineru_result_invalid')
        self._check()
        return bytes(data)

    def _cancel(self, task_id):
        # Cleanup uses the known task only, even after the caller's authorization ends.
        conn = HTTPConnection(self.host, self.port, timeout=2)
        try:
            conn.request('POST', f'/v1/tasks/{task_id}/cancel', headers={'Authorization': f'Bearer {self._token}'})
            conn.getresponse().close()
        except (OSError, HTTPException):
            pass
        finally:
            conn.close()

    def parse(self, path, *, data_id, batch_id='', on_batch=None, allowed=None, language=None):
        self._deadline = time.monotonic() + self.timeout_seconds
        self._allowed = allowed if allowed is not None else lambda: True
        if (not isinstance(data_id, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', data_id)
                or not isinstance(batch_id, str) or batch_id and LOCAL_RECEIPT.fullmatch(batch_id) is None
                or not batch_id and not callable(on_batch) or language is not None):
            raise ValueError('mineru_request_invalid')
        task_id, file_id = LOCAL_RECEIPT.fullmatch(batch_id).groups() if batch_id else (None, None)
        try:
            self._check()
            try:
                source = Path(path).open('rb')
            except OSError:
                raise ValueError('mineru_source_unavailable') from None
            with source:
                size = os.fstat(source.fileno()).st_size
                if not 0 < size <= 200_000_000:
                    raise ValueError('mineru_file_too_large')
                file = None
                if not batch_id:
                    receipt, file = self._create(source, size)
                    task_id, file_id = LOCAL_RECEIPT.fullmatch(receipt).groups()
                    try:
                        on_batch(receipt)
                    except Exception:
                        raise ValueError('mineru_batch_not_persisted') from None
                return self._poll(source, size, task_id, file_id, file)
        except ValueError as error:
            if task_id and str(error) in {'mineru_cancelled', 'mineru_batch_not_persisted', 'mineru_source_changed'}:
                self._cancel(task_id)
            raise
