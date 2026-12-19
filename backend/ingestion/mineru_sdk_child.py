"""One supervised official MinerU task; no Django, ORM or alternative parser."""
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import time
from zipfile import ZipFile, ZIP_STORED


def run_sdk(request, token, *, on_batch):
    """Use public SDK methods and retain their same-call structured result."""
    from mineru import FileParam, MinerU

    source = str(request['source'])
    batch_id = request['batch_id']
    resumed = bool(batch_id)
    deadline = time.monotonic() + request['timeout_seconds']
    with MinerU(token=token, base_url=request['base_url']) as client:
        if not batch_id:
            options = {'model': 'vlm', 'ocr': True, 'table': True, 'formula': True,
                       'file_params': {source: FileParam(data_id=request['data_id'])}}
            if request.get('language') is not None:
                options['language'] = request['language']
            batch_id = client.submit(source, **options)
            if not isinstance(batch_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', batch_id):
                raise ValueError('mineru_response_invalid')
            on_batch(batch_id)
        while True:
            if time.monotonic() >= deadline:
                raise ValueError('mineru_timeout')
            results = client.get_batch(batch_id)
            if not isinstance(results, list) or len(results) != 1:
                raise ValueError('mineru_response_invalid')
            result = results[0]
            if result.state == 'failed':
                raise ValueError(_failed_result_code(result))
            if result.state == 'waiting-file' and resumed:
                raise ValueError('mineru_upload_incomplete')
            if result.state == 'done':
                if (result.filename != Path(source).name
                        or not isinstance(result.content_list, list)
                        or not isinstance(result.markdown, str)):
                    raise ValueError('mineru_response_invalid')
                content = json.dumps(result.content_list, ensure_ascii=False, allow_nan=False).encode('utf-8')
                markdown = result.markdown.encode('utf-8')
                # Public save_all exposes the same call's per-page layout; only
                # that file is kept so table rows stay on their physical page.
                with tempfile.TemporaryDirectory(prefix='sdk-layout-',
                        dir=os.environ.get('MCP_RAG_SANDBOX_OUTPUT', str(Path(source).parent))) as directory:
                    saved = Path(result.save_all(directory)) / 'layout.json'
                    if saved.is_symlink() or (saved.exists() and not saved.is_file()):
                        raise ValueError('mineru_response_invalid')
                    if saved.is_file() and saved.stat().st_size > request['max_result_bytes']:
                        raise ValueError('mineru_result_too_large')
                    layout = saved.read_bytes() if saved.is_file() else None
                size = len(content) + len(markdown) + len(layout or b'')
                if size > request['max_result_bytes']:
                    raise ValueError('mineru_result_too_large')
                output = BytesIO()
                names = set()
                with ZipFile(output, 'w', compression=ZIP_STORED) as archive:
                    archive.writestr('content_list.json', content)
                    archive.writestr('full.md', markdown)
                    if layout is not None:
                        archive.writestr('layout.json', layout)
                    if len(result.images) > 5000:
                        raise ValueError('mineru_response_invalid')
                    for image in result.images:
                        name = image.name
                        path = PurePosixPath(name) if isinstance(name, str) else None
                        if (path is None or not name or path.is_absolute() or '..' in path.parts
                                or '\\' in name or ':' in name or '\x00' in name
                                or any(part in {'', '.'} for part in name.split('/'))
                                or name.casefold() in names or not isinstance(image.data, bytes)):
                            raise ValueError('mineru_response_invalid')
                        names.add(name.casefold())
                        # Images are already present in the immutable source
                        # preview. The structure adapter does not consume this
                        # second copy, which can exceed a large PDF's budget.
                    archive.writestr('sdk_result.json', json.dumps({
                        'sdk_version': 'mineru-open-sdk-0.2.5', 'batch_id': batch_id,
                        'task_id': result.task_id, 'state': 'done'}))
                if len(output.getbuffer()) > request['max_result_bytes']:
                    raise ValueError('mineru_result_too_large')
                return output.getvalue()
            if result.state not in {'waiting-file', 'pending', 'running', 'converting'}:
                raise ValueError('mineru_response_invalid')
            time.sleep(min(.5, max(0, deadline - time.monotonic())))


def _failed_result_code(result):
    """Classify only known provider failures; never persist its free text."""
    codes = {'-60018': 'mineru_quota_exceeded', '-60005': 'mineru_file_too_large',
             '-60006': 'mineru_page_limit', '-60009': 'mineru_queue_full',
             'A0202': 'mineru_auth_failed', 'A0211': 'mineru_token_expired'}
    code = codes.get(str(getattr(result, 'err_code', '')))
    if code:
        return code
    message = getattr(result, 'error', '')
    if isinstance(message, str) and len(message) <= 1024:
        text = message.casefold()
        if (re.search(r'(?<!\d)200(?!\d)', text)
                and re.search(r'page|页', text)
                and re.search(r'limit|exceed|超过|超出|上限|限制', text)):
            return 'mineru_page_limit'
    return 'mineru_parse_failed'


def _error_code(error):
    safe = {'mineru_timeout', 'mineru_response_invalid', 'mineru_parse_failed',
            'mineru_upload_incomplete', 'mineru_result_too_large', 'mineru_batch_not_persisted',
            'mineru_quota_exceeded', 'mineru_file_too_large', 'mineru_page_limit',
            'mineru_queue_full', 'mineru_auth_failed', 'mineru_token_expired'}
    if isinstance(error, ValueError) and str(error) in safe:
        return str(error)
    if isinstance(error, ImportError):
        return 'mineru_sdk_unavailable'
    codes = {'A0202': 'mineru_auth_failed', 'A0211': 'mineru_token_expired',
             '-60018': 'mineru_quota_exceeded', '-60005': 'mineru_file_too_large',
             '-60006': 'mineru_page_limit', '-60009': 'mineru_queue_full'}
    code = codes.get(str(getattr(error, 'code', '')))
    if code:
        return code
    if type(error).__name__ in {'TimeoutException', 'ConnectTimeout', 'ReadTimeout', 'TimeoutError'}:
        return 'mineru_timeout'
    status = getattr(getattr(error, 'response', None), 'status_code', None)
    if status in {401, 403}:
        return 'mineru_auth_failed'
    if status == 429:
        return 'mineru_rate_limited'
    return 'mineru_api_error'


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='strict')
    request = json.loads(sys.argv[1])
    request['source'] = os.environ['MCP_RAG_SANDBOX_INPUT']
    root = Path(os.environ['MCP_RAG_SANDBOX_OUTPUT'])
    token = sys.stdin.buffer.read(8193).decode('ascii')
    if not token or len(token) > 8192 or any(ord(char) < 33 or ord(char) > 126 for char in token):
        raise ValueError('mineru_not_configured')

    def on_batch(batch_id):
        # Submit includes upload in the public SDK. Persist the returned batch
        # before any query; an unknown submission must never be retransmitted.
        pending = root / 'batch.json.tmp'
        with pending.open('x', encoding='utf-8') as stream:
            json.dump({'batch_id': batch_id}, stream)
        pending.replace(root / 'batch.json')
        deadline = time.monotonic() + request['timeout_seconds']
        while not (root / 'batch.ack').is_file():
            if time.monotonic() >= deadline:
                raise ValueError('mineru_batch_not_persisted')
            time.sleep(.05)

    result = run_sdk(request, token, on_batch=on_batch)
    with (root / 'result.zip').open('xb') as stream:
        stream.write(result)
    sys.stdout.write(json.dumps({'state': 'done'}))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        sys.stdout.write(json.dumps({'error_code': _error_code(error)}))
        sys.exit(1)
