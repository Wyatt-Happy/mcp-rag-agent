"""Official MinerU SDK task adapter; authorization and reservations stay in Django."""
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import urlsplit

from operations.disk_space import DiskSpaceError


MINERU_CLIENT_ERROR_CODES = frozenset({
    'mineru_api_error', 'mineru_auth_failed', 'mineru_batch_not_persisted',
    'mineru_cancelled', 'mineru_configuration_invalid', 'mineru_file_too_large',
    'mineru_http_error', 'mineru_network_error', 'mineru_not_configured',
    'mineru_page_limit', 'mineru_parse_failed', 'mineru_queue_full',
    'mineru_quota_exceeded', 'mineru_rate_limited', 'mineru_request_invalid',
    'mineru_response_invalid', 'mineru_result_too_large', 'mineru_sdk_unavailable',
    'mineru_source_changed', 'mineru_source_unavailable', 'mineru_timeout',
    'mineru_tls_failed', 'mineru_token_expired', 'mineru_upload_incomplete',
    'mineru_local_submit_unknown', 'mineru_local_task_lost', 'mineru_local_unavailable',
    'mineru_local_auth_failed',
    'mineru_transport_mismatch',
})


def is_local_mineru_receipt(value):
    return isinstance(value, str) and value.startswith('localv1_')


def public_mineru_url():
    """Only an explicit operator choice may select a remote SDK destination."""
    value = os.environ.get('MCP_RAG_MINERU_PUBLIC_API_URL', '').strip()
    if os.environ.get('MCP_RAG_MINERU_ALLOW_PUBLIC') != '1' or not value:
        raise ValueError('mineru_not_configured')
    try:
        url = urlsplit(value)
        if (url.scheme != 'https' or not url.hostname or url.port == 0
                or url.username is not None or url.netloc.endswith(':')
                or not re.fullmatch(r'[A-Za-z0-9.-]+(?::[0-9]+)?', url.netloc)
                or url.path not in ('/api/v4', '/api/v4/') or '?' in value or '#' in value
                or not value.isascii() or not value.isprintable() or ' ' in value):
            raise ValueError
    except ValueError:
        raise ValueError('mineru_configuration_invalid') from None
    return value.rstrip('/')


def configured_mineru_client(endpoint, **options):
    if endpoint:
        from .mineru_local_client import LocalMineruClient
        return LocalMineruClient(endpoint=endpoint, **options)
    return MineruClient(**options)


class MineruClient:
    """One existing bounded task, one public SDK process, one persisted batch."""

    def __init__(self, *, token=None, timeout_seconds=240,
                 max_result_bytes=64 * 1024 * 1024, space_budget=None):
        # A credential alone must never authorize sending PDF contents off the host.
        self._base_url = public_mineru_url()
        self._token = self._read_token(token)
        if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
                or not math.isfinite(timeout_seconds) or timeout_seconds <= 0
                or type(max_result_bytes) is not int or max_result_bytes <= 0):
            raise ValueError('mineru_configuration_invalid')
        self.timeout_seconds = float(timeout_seconds)
        self.max_result_bytes = max_result_bytes
        self.space_budget = space_budget
        self._deadline = 0.0
        self._allowed = lambda: False

    @staticmethod
    def _read_token(token):
        if token is None:
            token = os.environ.get('MCP_RAG_MINERU_API_KEY', '')
            if not token:
                filename = os.environ.get('MCP_RAG_MINERU_API_KEY_FILE', '')
                if filename:
                    try:
                        with Path(filename).open('r', encoding='utf8') as secret:
                            token = secret.read(8193).strip()
                    except (OSError, UnicodeError):
                        raise ValueError('mineru_not_configured') from None
        if (not isinstance(token, str) or not token or len(token) > 8192
                or any(ord(character) < 33 or ord(character) > 126 for character in token)):
            raise ValueError('mineru_not_configured')
        return token

    def _check(self):
        if time.monotonic() >= self._deadline:
            raise ValueError('mineru_timeout')
        try:
            allowed = self._allowed()
        except DiskSpaceError:
            raise
        except Exception:
            raise ValueError('mineru_cancelled') from None
        if allowed is not True:
            raise ValueError('mineru_cancelled')
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('mineru_timeout')
        return min(5.0, remaining)

    def parse(self, path, *, data_id, batch_id='', on_batch=None, allowed=None, language=None):
        from .sandbox import run_bounded_command

        if is_local_mineru_receipt(batch_id):
            raise ValueError('mineru_transport_mismatch')
        self._deadline = time.monotonic() + self.timeout_seconds
        self._allowed = allowed if allowed is not None else lambda: True
        self._check()
        if (not isinstance(data_id, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', data_id)
                or not isinstance(batch_id, str)
                or batch_id and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', batch_id)
                or language is not None and (
                    not isinstance(language, str) or not re.fullmatch(r'[A-Za-z]{2,16}(?:-[A-Z]{2})?', language))):
            raise ValueError('mineru_request_invalid')
        source = Path(path)
        try:
            source_size = source.stat().st_size
        except OSError:
            raise ValueError('mineru_source_unavailable') from None
        if not 0 < source_size <= 200_000_000:
            raise ValueError('mineru_file_too_large')
        with tempfile.TemporaryDirectory(prefix='mineru-sdk-', dir=source.parent) as directory:
            root = Path(directory)
            persisted = batch_id
            callback_error = ''

            def confirm_batch():
                nonlocal persisted, callback_error
                self._check()
                receipt = root / 'batch.json'
                if persisted or not receipt.exists():
                    return True
                try:
                    if receipt.is_symlink() or receipt.stat().st_size > 512 or receipt.stat().st_nlink != 1:
                        raise ValueError
                    record = json.loads(receipt.read_text(encoding='utf-8'))
                    new_batch = record.get('batch_id') if isinstance(record, dict) else None
                    if (set(record) != {'batch_id'} or not isinstance(new_batch, str)
                            or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', new_batch)):
                        raise ValueError
                except (OSError, ValueError, TypeError, UnicodeError):
                    callback_error = 'mineru_response_invalid'
                    raise ValueError(callback_error) from None
                try:
                    if on_batch is not None:
                        on_batch(new_batch)
                except Exception:
                    callback_error = 'mineru_batch_not_persisted'
                    raise ValueError(callback_error) from None
                self._check()
                (root / 'batch.ack').write_bytes(b'1')
                persisted = new_batch
                return True

            request = {'data_id': data_id, 'batch_id': batch_id, 'base_url': self._base_url,
                'max_result_bytes': self.max_result_bytes, 'timeout_seconds': self.timeout_seconds}
            if language is not None:
                request['language'] = language
            result = run_bounded_command(
                [sys.executable, '-I', str(Path(__file__).with_name('mineru_sdk_child.py')),
                 json.dumps(request, separators=(',', ':'))],
                input_path=source, output_dir=root,
                # Public save_all temporarily writes the full provider ZIP;
                # only its bounded structures leave the supervised child.
                limits={'output_bytes': 256 * 1024 * 1024 + self.max_result_bytes + 4096,
                        'wall_seconds': max(1, math.ceil(self._deadline - time.monotonic()))},
                allowed=confirm_batch, space_budget=self.space_budget,
                trusted_mineru=True, stdin_data=self._token.encode('ascii'))
            if callback_error:
                raise ValueError(callback_error)
            if result.timed_out:
                raise ValueError('mineru_timeout')
            if result.cancelled:
                self._check()
                raise ValueError('mineru_cancelled')
            if result.output_limited:
                raise ValueError('mineru_result_too_large')
            self._check()
            try:
                response = json.loads(result.stdout)
            except (ValueError, TypeError):
                raise ValueError('mineru_response_invalid') from None
            if result.returncode != 0:
                code = response.get('error_code') if isinstance(response, dict) else None
                raise ValueError(code if code in MINERU_CLIENT_ERROR_CODES else 'mineru_api_error')
            confirm_batch()
            if not persisted or response != {'state': 'done'}:
                raise ValueError('mineru_batch_not_persisted')
            output = root / 'result.zip'
            if (not output.is_file() or output.is_symlink()
                    or not 0 < output.stat().st_size <= self.max_result_bytes
                    or output.stat().st_nlink != 1):
                raise ValueError('mineru_response_invalid')
            data = output.read_bytes()
            self._check()
            return data
