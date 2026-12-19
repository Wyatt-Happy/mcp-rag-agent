"""Fixed native pre-extraction child; no ORM, formal IDs or service secrets."""
import hashlib
import json
import os
import sys
from pathlib import Path


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='strict')
    request = json.loads(sys.argv[1])
    from django.conf import settings
    settings.configure(**request['settings'])
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ingestion.source_fragments import IntakeSource
    from ingestion.parsers import parse_intake_input
    from ingestion.safety import ArchiveSafetyError
    from ingestion.intake_preview import _review_result

    source = IntakeSource(**request['source'])
    parser = request['parser']
    path = Path(os.environ['MCP_RAG_SANDBOX_INPUT'])
    digest = hashlib.sha256()
    count = 0
    with path.open('rb') as stream:
        for data in iter(lambda: stream.read(64 * 1024), b''):
            count += len(data)
            if count > source.byte_size:
                raise ValueError('intake_source_changed')
            digest.update(data)
    if count != source.byte_size or digest.hexdigest() != source.source_sha256:
        raise ValueError('intake_source_changed')
    try:
        chunks, flags = parse_intake_input(path, source, parser)
        if any(type(flag) is not str or not flag.isascii() or not 0 < len(flag) <= 64 for flag in flags):
            raise ValueError('invalid_risk_flag')
        flags = sorted(set(flags))
        if flags:
            reason = 'empty_content' if flags == ['empty_content'] else 'quality_review'
            product = _review_result(source, parser, reason, flags[:32])
        elif not chunks:
            product = _review_result(source, parser, 'empty_content')
        else:
            fragments = []
            total = 0
            truncated = False
            for chunk in chunks:
                if not chunk.text.strip():
                    continue
                if len(fragments) >= 16 or total >= 8192:
                    truncated = True
                    break
                text = chunk.text[:min(1024, 8192 - total)]
                truncated = truncated or len(text) < len(chunk.text)
                locator = {key: value for key, value in chunk.locator.items()
                    if key in {'page', 'section', 'sheet', 'cell'} and (
                        type(value) is int and value > 0 if key == 'page' else
                        type(value) is str and bool(value.strip()))}
                if not locator or len(json.dumps(locator, ensure_ascii=False).encode('utf-8')) > 2048:
                    raise ValueError('invalid_intake_locator')
                fragments.append({'text': text, 'locator': locator})
                total += len(text)
            product = {**_review_result(source, parser, 'empty_content'), 'status': 'sampled',
                       'reason_code': None, 'fragments': fragments, 'sample_truncated': truncated}
    except ArchiveSafetyError as error:
        reason = 'archive_limit' if error.code.startswith('office_archive_') else 'quality_review'
        product = _review_result(source, parser, reason, [error.code])
    except ImportError:
        product = _review_result(source, parser, 'parser_unavailable')
    except Exception as error:
        code = str(error)
        if code in {'pdf_page_limit', 'pdf_pixel_limit'}:
            product = _review_result(source, parser, 'pdf_limit', [code])
        elif code == 'pdf_backend_unavailable':
            product = _review_result(source, parser, 'parser_unavailable')
        elif code in {'xml_external_entity', 'pdf_encrypted'}:
            product = _review_result(source, parser, 'quality_review', [code])
        else:
            product = _review_result(source, parser, 'parse_failed')
    sys.stdout.write(json.dumps(product, ensure_ascii=True, allow_nan=False))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        # The parent handles the failed process without persisting paths or traceback text.
        sys.exit(1)
