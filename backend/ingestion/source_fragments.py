"""Ephemeral upload sources; these objects are never formal evidence versions."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class IntakeSource:
    upload_session_id: int
    upload_id: str
    routing_revision: int
    source_sha256: str
    byte_size: int

    def __post_init__(self):
        if (any(type(value) is not int or value < 1 for value in (
                self.upload_session_id, self.routing_revision, self.byte_size))
                or type(self.upload_id) is not str
                or re.fullmatch(r'[0-9a-f]{32}', self.upload_id) is None
                or type(self.source_sha256) is not str
                or re.fullmatch(r'[0-9a-f]{64}', self.source_sha256) is None):
            raise ValueError('Invalid intake source')


@dataclass(frozen=True)
class IntakeFragment:
    source: IntakeSource
    chunk_id: str
    text: str
    locator: dict
    parent_id: None = None
    content_kind: str = 'paragraph'
    source_spans: tuple | list = ()
    section_path: tuple | list = ()
    table_data: dict | None = None
    context_header: str = ''
    table_id: str | None = None

    def __post_init__(self):
        if (type(self.source) is not IntakeSource
                or type(self.chunk_id) is not str
                or not self.chunk_id.startswith(f'intake:{self.source.upload_id}:')
                or len(self.chunk_id) <= len(f'intake:{self.source.upload_id}:')
                or self.parent_id is not None or not isinstance(self.text, str)
                or not self.text.strip() or not isinstance(self.locator, dict) or not self.locator
                or not isinstance(self.content_kind, str) or not self.content_kind
                or not isinstance(self.source_spans, (tuple, list))
                or not isinstance(self.section_path, (tuple, list))
                or self.table_data is not None and not isinstance(self.table_data, dict)
                or not isinstance(self.context_header, str)
                or self.table_id is not None and not isinstance(self.table_id, str)):
            raise ValueError('Invalid intake fragment')


def source_prefix(source):
    """Only a real formal version or an explicit private upload source."""
    if type(source) is int and source > 0:
        return str(source)
    if type(source) is IntakeSource:
        return f'intake:{source.upload_id}'
    raise ValueError('Invalid fragment source')


def make_source_chunk(chunk_id, source, text, locator, parent_id=None,
                      content_kind='paragraph', source_spans=(), section_path=(),
                      table_data=None, context_header='', table_id=None):
    source_prefix(source)
    if type(source) is IntakeSource:
        return IntakeFragment(source, chunk_id, text, locator, parent_id, content_kind,
                              source_spans, section_path, table_data, context_header, table_id)
    from .chunks import EvidenceChunk
    return EvidenceChunk(chunk_id, source, text, locator, parent_id, content_kind,
                         source_spans, section_path, table_data, context_header, table_id)
