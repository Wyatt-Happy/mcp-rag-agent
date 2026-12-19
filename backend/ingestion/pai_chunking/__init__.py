"""Fixed PAI-RAG markdown chunking mapped to original evidence text slices."""
from contextvars import ContextVar
import re
import string


PAI_CHUNKER_REVISION = 'bd84ac17b1125814cae0f4e6dc8054bbc1d64693'
PAI_CHUNKING_ERROR_CODES = frozenset({'pai_chunking_unavailable', 'pai_chunking_failed',
    'pai_source_mapping_invalid', 'pai_chunk_budget_exceeded', 'pai_chunking_base_parser_required'})
_counter = ContextVar('pai_chunk_tokenizer', default=None)


def estimate_tokens_in_text(text):
    tokenizer = _counter.get()
    return len(tokenizer(text)) if tokenizer is not None else len(text)


def source_spans(text, size, overlap, tokenizer, *, source_id, metadata):
    """Use the public upstream parser, retaining only exact source intervals."""
    try:
        from llama_index.core.node_parser import SentenceSplitter
        from llama_index.core.node_parser.text.utils import split_by_sentence_tokenizer_internal
        from llama_index.core.schema import Document
        from nltk.tokenize.punkt import PunktSentenceTokenizer
        from .parser import MarkdownNodeParser
    except ImportError:
        raise ValueError('pai_chunking_unavailable') from None

    # The public Llama splitter accepts this callback. An untrained Punkt
    # tokenizer is also its default, but constructing it directly avoids the
    # global helper's unrelated runtime stopword/punkt resource downloads.
    sentence_tokenizer = PunktSentenceTokenizer()
    base = SentenceSplitter(chunk_size=size, chunk_overlap=overlap,
        tokenizer=tokenizer if tokenizer is not None else list,
        paragraph_separator='\n\n',
        chunking_tokenizer_fn=lambda value: split_by_sentence_tokenizer_internal(value, sentence_tokenizer))
    # MinerU has already separated headings/tables. Treat the remaining block
    # as literal text so markdown punctuation cannot erase original evidence.
    markdown = re.sub('([' + re.escape(string.punctuation) + '])',
                      lambda match: '\\' + match[0], text)
    document = Document(id_=source_id, text=markdown, metadata=dict(metadata))
    count = 0

    def node_id(_index, _document):
        nonlocal count
        count += 1
        return f'{source_id}:pai:{count}'

    marker = _counter.set(tokenizer)
    try:
        parser = MarkdownNodeParser(chunk_size=size, chunk_overlap=overlap,
                                    base_parser=base, id_func=node_id)
        nodes = parser.get_nodes_from_documents([document], show_progress=False)
    except Exception:
        raise ValueError('pai_chunking_failed') from None
    finally:
        _counter.reset(marker)

    # Markdown can normalize blank lines. Align only whitespace changes and
    # return the unchanged source slice; non-whitespace loss or invention fails.
    positions = [match.start() for match in re.finditer(r'\S', text)]
    compact = ''.join(text[position] for position in positions)
    spans, cursor, covered = [], 0, 0
    for node in nodes:
        value = ''.join(node.text.split())
        if not value:
            continue
        start = compact.find(value, cursor)
        while start >= 0 and start + len(value) <= covered:
            start = compact.find(value, start + 1)
        end = start + len(value)
        if start < 0 or start > covered or end <= covered:
            raise ValueError('pai_source_mapping_invalid')
        source_start, source_end = positions[start], positions[end - 1] + 1
        if estimate_size(text[source_start:source_end], tokenizer) > size:
            raise ValueError('pai_chunk_budget_exceeded')
        if spans and source_start < spans[-1][1] and estimate_size(
                text[source_start:spans[-1][1]], tokenizer) > overlap:
            raise ValueError('pai_source_mapping_invalid')
        spans.append((source_start, source_end))
        cursor = start + 1 if overlap else end
        covered = end
    if not spans or covered != len(compact):
        raise ValueError('pai_source_mapping_invalid')
    return spans


def estimate_size(text, tokenizer):
    return len(tokenizer(text)) if tokenizer is not None else len(text)
