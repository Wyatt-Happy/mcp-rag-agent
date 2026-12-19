"""Bounded risk findings; these checks never execute document content.

The helpers in this module are deliberately *preflight* checks.  They keep
untrusted bytes out of active content handlers and bound metadata traversal,
but they do not claim to provide a kernel/container sandbox or antivirus
coverage.  The trusted worker must still invoke a separately configured
scanner and production OS isolation.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from pathlib import PurePosixPath
import unicodedata
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

from django.conf import settings


SAFETY_RULE_VERSION = 'parser-risk-v1'
SANDBOX_PROTOCOL_VERSION = 'local-parser-sandbox-v1'


class ArchiveSafetyError(ValueError):
    """A ZIP/OOXML budget or path rule was violated before extraction."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ParserResourceLimits:
    """Application-level parser budget recorded with every parse task.

    These values are a contract for a future low-privilege worker.  The
    current local runner enforces input/archive/page/output checks and stale
    task recovery; it cannot enforce CPU, memory, PID or network namespaces.
    """

    input_bytes: int
    output_bytes: int
    wall_seconds: int
    cpu_seconds: int = 300
    memory_bytes: int = 2 * 1024 * 1024 * 1024
    process_count: int = 64
    file_descriptors: int = 256
    network: bool = False
    credentials: bool = False


def parser_resource_limits(parser='routing'):
    """Return a serialisable, version-independent parser budget snapshot."""
    limits = asdict(ParserResourceLimits(
        input_bytes=getattr(settings, 'MCP_RAG_PARSE_INPUT_BYTES', 1024 * 1024 * 1024),
        output_bytes=getattr(settings, 'MCP_RAG_PARSE_OUTPUT_BYTES', 2 * 1024 * 1024 * 1024),
        wall_seconds=getattr(settings, 'MCP_RAG_PARSE_TIMEOUT_SECONDS', 300),
    ))
    if parser == 'docx' and getattr(settings, 'MCP_RAG_MINERU_LOCAL_API_URL', ''):
        # Frozen at creation. Retries of older jobs keep their original page layout.
        limits['raster_workers'] = 12
    return limits


def sandbox_record(parser='routing', *, status='queued', error_code=''):
    """Build the local execution record without claiming OS isolation."""
    record = {
        'protocol_version': SANDBOX_PROTOCOL_VERSION,
        'parser': parser,
        'network': 'disabled-contract',
        'credentials': 'not-mounted-contract',
        'read_scope': 'single-source-snapshot',
        'output_scope': 'dedicated-staging-contract',
        'status': status,
    }
    if error_code:
        record['error_code'] = error_code
    return record


def reject_unsafe_xml(data):
    """Reject DTD/entity declarations before ElementTree sees untrusted XML."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError('XML input must be bytes')
    # Do not limit this check to a short header.  XML permits miscellaneous
    # whitespace before the document type declaration, so an attacker could
    # move a DTD/entity marker past the old 1 KiB window.  Searching the
    # original bytes avoids copying a potentially large OOXML part while
    # still rejecting the exact, case-sensitive XML keywords.
    if b'<!DOCTYPE' in data or b'<!ENTITY' in data:
        raise ValueError('xml_external_entity')


def enforce_archive_budget(archive, *, max_entries=None,
                           max_expanded_bytes=None, max_ratio=None):
    """Check OOXML ZIP metadata before reading any member payload."""
    max_entries = max_entries if max_entries is not None else getattr(
        settings, 'MCP_RAG_MAX_ARCHIVE_ENTRIES', 5000)
    max_expanded_bytes = max_expanded_bytes if max_expanded_bytes is not None else getattr(
        settings, 'MCP_RAG_MAX_ARCHIVE_EXPANDED_BYTES', 1024 * 1024 * 1024)
    max_ratio = max_ratio if max_ratio is not None else getattr(
        settings, 'MCP_RAG_MAX_ARCHIVE_RATIO', 100)
    entries = archive.infolist()
    if len(entries) > max_entries:
        raise ArchiveSafetyError('office_archive_entry_limit')
    expanded = 0
    max_seen_ratio = 0.0
    for entry in entries:
        entry_path = PurePosixPath((entry.filename or '').replace('\\', '/'))
        if entry_path.is_absolute() or '..' in entry_path.parts or entry.flag_bits & 1:
            raise ArchiveSafetyError('unsafe_archive_path')
        expanded += max(0, int(entry.file_size))
        if expanded > max_expanded_bytes:
            raise ArchiveSafetyError('office_archive_expanded_limit')
        ratio = entry.file_size / max(entry.compress_size, 1)
        max_seen_ratio = max(max_seen_ratio, ratio)
        if ratio > max_ratio:
            raise ArchiveSafetyError('office_archive_compression_ratio')
    return {
        'entry_count': len(entries),
        'expanded_bytes': expanded,
        'max_compression_ratio': max_seen_ratio,
    }


def office_risk_flags(archive, prefix):
    flags = set()
    for name in archive.namelist():
        lowered = name.lower()
        if lowered.endswith('vbaproject.bin'):
            flags.add('macro_present')
        if lowered.startswith(prefix + '/embeddings/'):
            flags.add('embedded_objects_present')
        if lowered.startswith(prefix + '/externallinks/'):
            flags.add('external_links_present')
        if not lowered.endswith('.rels'):
            continue
        relationship_bytes = archive.read(name)
        try:
            reject_unsafe_xml(relationship_bytes)
            root = ET.fromstring(relationship_bytes)
        except (ValueError, ET.ParseError):
            flags.add('xml_external_entity')
            continue
        for relationship in root:
            if relationship.tag.rsplit('}', 1)[-1] != 'Relationship':
                continue
            target = relationship.get('Target', '').strip().replace('\\', '/')
            mode = relationship.get('TargetMode', '').strip().lower()
            if mode == 'external' or urlsplit(target).scheme or target.startswith('//'):
                flags.add('external_links_present')
    return sorted(flags)


def unicode_findings(text, limit=200):
    if type(limit) is not int or limit < 0:
        raise ValueError('Invalid unicode finding limit')
    findings = []
    overflow = False
    stack = []

    def add(offset, reason):
        nonlocal overflow
        # ``limit`` is a hard cap.  The previous ``<=`` admitted one finding
        # when callers requested zero, which could make a supposedly empty
        # safety record disclose an arbitrary text offset.
        if len(findings) < limit:
            findings.append({'offset': offset, 'codepoint': f'U+{ord(text[offset]):04X}',
                             'reason': reason})
        else:
            overflow = True

    for offset, char in enumerate(text):
        code = ord(char)
        if code in {0x202D, 0x202E}:
            add(offset, 'bidi_override')
        if code in {0x202A, 0x202B, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068}:
            stack.append((offset, 'isolate' if code >= 0x2066 else 'embedding'))
        elif code == 0x202C:
            if stack and stack[-1][1] == 'embedding':
                stack.pop()
            else:
                add(offset, 'unpaired_bidi')
        elif code == 0x2069:
            isolate = next((index for index in range(len(stack) - 1, -1, -1)
                            if stack[index][1] == 'isolate'), None)
            if isolate is None:
                add(offset, 'unpaired_bidi')
            else:
                del stack[isolate:]
        elif code in {0x200B, 0x2060, 0xFEFF, 0x00AD, 0x034F}:
            before = text[offset - 1] if offset else ''
            after = text[offset + 1] if offset + 1 < len(text) else ''
            if ((before.isalnum() or before in '-+−') and (after.isalnum() or not after)
                    or not before and after.isalnum()):
                add(offset, 'invisible_in_token')
        elif 0x206A <= code <= 0x206F:
            add(offset, 'deprecated_direction_control')
        elif unicodedata.category(char) == 'Cc' and char not in '\n\r\t':
            add(offset, 'unexpected_control')
    for offset, _ in stack:
        add(offset, 'unpaired_bidi')
    return sorted(findings, key=lambda item: item['offset'])[:limit], overflow


def unicode_record(chunks, limit=200):
    if type(limit) is not int or limit < 0:
        raise ValueError('Invalid unicode finding limit')
    findings = []
    truncated = False
    for chunk in chunks:
        remaining = limit - len(findings)
        items, overflow = unicode_findings(chunk.text, max(0, remaining))
        findings.extend({'chunk_id': chunk.chunk_id, 'locator': dict(chunk.locator), **item}
                        for item in items)
        truncated = truncated or overflow
    return {'safety_rule_version': SAFETY_RULE_VERSION,
            'unicode_findings': findings, 'unicode_findings_truncated': truncated}


def text_risk_flags(chunks):
    record = unicode_record(chunks)
    return ['unicode_control_chars'] if (record['unicode_findings']
                                        or record['unicode_findings_truncated']) else []


def pdf_risk_flags(reader, max_nodes=100000, max_depth=256):
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

    flags = set()
    pending = [(reader.trailer, 0)]
    seen = set()
    visited = 0
    while pending:
        node, depth = pending.pop()
        visited += 1
        if visited > max_nodes or depth > max_depth:
            flags.add('pdf_risk_inspection_incomplete')
            break
        if isinstance(node, IndirectObject):
            key = ('reference', node.idnum, node.generation)
            if key in seen:
                continue
            seen.add(key)
            try:
                node = node.get_object()
            except Exception:
                flags.add('pdf_risk_inspection_incomplete')
                continue
        if not isinstance(node, (DictionaryObject, ArrayObject)):
            continue
        key = ('container', id(node))
        if key in seen:
            continue
        seen.add(key)
        if isinstance(node, DictionaryObject):
            try:
                action = node.get('/S')
                kind = node.get('/Type')
                if isinstance(action, IndirectObject):
                    action = action.get_object()
                if isinstance(kind, IndirectObject):
                    kind = kind.get_object()
                if action == '/JavaScript' or '/JS' in node or '/JavaScript' in node:
                    flags.add('pdf_javascript_present')
                if action == '/Launch':
                    flags.add('pdf_launch_action_present')
                if kind == '/EmbeddedFile' or '/EF' in node or '/EmbeddedFiles' in node:
                    flags.add('pdf_embedded_file_present')
                if action in {'/URI', '/GoToR', '/SubmitForm', '/ImportData'}:
                    flags.add('pdf_external_links_present')
                if '/RichMediaContent' in node or kind == '/RichMedia':
                    flags.add('pdf_rich_media_present')
                if len(node) + len(pending) + visited > max_nodes:
                    flags.add('pdf_risk_inspection_incomplete')
                    break
                values = node.values()
            except Exception:
                flags.add('pdf_risk_inspection_incomplete')
                continue
        else:
            values = node
        # Never decode stream bytes; object names and dictionaries carry actions.
        if len(pending) + len(values) + visited > max_nodes:
            flags.add('pdf_risk_inspection_incomplete')
            break
        pending.extend((value, depth + 1) for value in values)
    return sorted(flags)
