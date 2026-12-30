"""Django workspace adapters for the framework's answer and citation protocol."""
import json
import re
from itertools import pairwise
from types import SimpleNamespace

from agent_runtime import workspace_answer as answers
from agent_runtime.answer_review import body_focus, calendar_interval, publication_gap
from agent_runtime.web_research import calendar_dates
from agent_runtime.workspace_answer import (
    INTENT_DIRECT,
    INTENT_MAX_TOKENS,
    INTENT_RETRIEVE,
    INTENT_REUSE,
    INTENT_WEB,
    INTENT_WORDS,
    REFUSAL,
    claims_for,
    intent_prompt,
    mixed_answer_prompt,
    parse_intent,
    retain_verified_measurements,
)
from django.conf import settings
from django.utils import timezone
from retrieval.workbook_evidence import record_view, rule_view

from .answer_calculation import CalculationStream, render_calculation_answer
from .context_budget import DEFAULT_EVIDENCE_CONTEXT_MAX_CHARS, compact_evidence_contexts

__all__ = (
    'INTENT_DIRECT', 'INTENT_MAX_TOKENS', 'INTENT_RETRIEVE', 'INTENT_REUSE',
    'INTENT_WEB', 'INTENT_WORDS', 'REFUSAL', 'CitedStream', 'bound_pdf_page_ranges', 'calculation_prompt',
    'calculation_requested', 'calculation_sources', 'cited_prompt', 'claims_for', 'direct_prompt',
    'intent_prompt', 'mixed_answer_prompt', 'parse_intent', 'render_calculation_answer', 'render_mixed_answer',
    'retain_verified_measurements',
)

_ASSISTANT = '你是 MCP RAG Agent，帮助用户理解和整理知识。'


class CitedStream(answers.CitedStream):
    def __init__(self, evidence_count, *, allow_uncited=False, web_urls=None):
        super().__init__(evidence_count, allow_uncited=allow_uncited, calculations=CalculationStream(),
                         web_urls=web_urls)


def _source_identity(chunk):
    """The owning, already authorized source; a body cross-reference is not it."""
    version = getattr(chunk, 'version', None)
    document = getattr(version, 'document', None)
    name = getattr(document, 'name', None)
    version_id = getattr(chunk, 'version_id', None)
    if (not isinstance(name, str) or not name.strip() or type(version_id) is not int or version_id < 1
            or getattr(version, 'pk', None) != version_id):
        return {}
    number = getattr(version, 'standard_number', '') or getattr(document, 'standard_number', '')
    return {'file_name': name, 'version_id': version_id,
            'standard_number': number if isinstance(number, str) else ''}


def _docx_structure(chunk, source):
    """Project verified paragraph metadata alongside the original quotation."""
    locator = getattr(chunk, 'locator', None) or {}
    paragraph = locator.get('paragraph')
    if (not source.get('file_name', '').lower().endswith('.docx')
            or type(paragraph) is not int or paragraph < 1
            or locator.get('extraction') or getattr(chunk, 'content_kind', None) == 'parent'):
        return {}
    result: dict[str, object] = {'paragraph': paragraph}
    style = locator.get('section')
    if isinstance(style, str) and style and style != f'paragraph-{paragraph}':
        result['style_id'] = style
    outline = locator.get('outline_level')
    if type(outline) is int and 0 <= outline < 9:
        result['outline_level'] = outline + 1
    has_outline = 'outline_level' in result
    path = getattr(chunk, 'section_path', ()) or ()
    heading_path = path[:-1] if has_outline else path
    parents = [span for span in getattr(chunk, 'source_spans', ()) or ()
               if isinstance(span, dict) and type(span.get('paragraph')) is int
               and 0 < span['paragraph'] < paragraph and type(span.get('outline_level')) is int
               and 0 <= span['outline_level'] < (outline if has_outline else 9)]
    if (heading_path and len(heading_path) == len(parents)
            and all(a['paragraph'] < b['paragraph'] and a['outline_level'] < b['outline_level']
                    for a, b in pairwise(parents))):
        parent = parents[-1]
        result['direct_heading'] = {'text': heading_path[-1], 'heading_paragraph': parent['paragraph'],
                                    'outline_level': parent['outline_level'] + 1}
    return result


def bound_pdf_page_ranges(chunk, citation):
    """Project physical pages only from a citation bound to the current PDF artifact."""
    if not citation or not _source_identity(chunk).get('file_name', '').lower().endswith('.pdf'):
        return []
    locator = citation['locator']
    binding = locator.get('preview_binding')
    page = locator.get('page')
    if (not isinstance(binding, dict) or type(page) is not int or page < 1
            or citation['chunk_id'] != chunk.evidence_reference
            or citation['version_id'] != chunk.version_id
            or citation['source_chunk_id'] != chunk.chunk_id
            or citation['parse_artifact_id'] != chunk.parse_artifact_id
            or binding.get('artifact_id') is None or binding['artifact_id'] != chunk.parse_artifact_id
            or {key: value for key, value in locator.items() if key != 'preview_binding'} != chunk.locator):
        return []
    pages = {span['page'] for span in chunk.source_spans
             if isinstance(span, dict) and type(span.get('page')) is int and span['page'] > 0}
    if pages and page not in pages:
        return []

    ranges: list[list[int]] = []
    for physical_page in sorted(pages or {page}):
        if ranges and ranges[-1][1] + 1 == physical_page:
            ranges[-1][1] = physical_page
        else:
            ranges.append([physical_page, physical_page])
    return ranges


def _numbered_evidence(chunks, web=(), *, record=None, citations=(), question=''):
    evidence = []
    by_reference = {citation['chunk_id']: citation for citation in citations}
    if record:
        parent_contexts = [''] * len(chunks)
    else:
        budget = getattr(settings, 'MCP_RAG_EVIDENCE_CONTEXT_MAX_CHARS', DEFAULT_EVIDENCE_CONTEXT_MAX_CHARS)
        parent_contexts = compact_evidence_contexts(chunks, max_total_chars=budget)
    for chunk, parent_context in zip(chunks, parent_contexts):
        source = _source_identity(chunk)
        pages = bound_pdf_page_ranges(chunk, by_reference.get(getattr(chunk, 'evidence_reference', None)))
        if record and (getattr(chunk, 'table_data', None) or {}).get('kind') in ('xlsx_rows', 'xls_rows'):
            evidence.append(json.dumps({'source': source, 'text': _citable_text(chunk, record)},
                                       ensure_ascii=False))
            continue
        structure = _docx_structure(chunk, source) if not record else {}
        evidence.append(json.dumps({'source': source, 'text': _citable_text(chunk, record),
                           'context': parent_context,
                           'section': [] if record else getattr(chunk, 'section_path', []),
                           'structure': '' if record else getattr(chunk, 'context_header', ''),
                           **({'docx_structure': structure} if structure else {}),
                           **({'pdf_page_ranges': pages} if pages else {}),
                           'list_coverage': getattr(chunk, 'retrieval_list_coverage', ''),
                           'representation': ('派生公式文本：原对象转换/官方图片OCR；须核对原图、符号与条件'
                               if getattr(chunk, 'locator', {}).get('formula_sources')
                               or getattr(chunk, 'locator', {}).get('extraction') == 'mineru_docx_raster_ocr' else '原文文本')}, ensure_ascii=False))
    # Public web pages follow the files and keep the same numbering.
    calendar = calendar_dates(question, timezone.localdate()) if web else {}
    for page in web:
        body = page.get('source_kind') == 'body'
        row = {'text': page['snippet'], 'context': f"网络来源：{page['title']} {page['url']}",
               'representation': '正文摘录' if body else '网页摘录'}
        if body and (focus := body_focus(question, page['snippet'])):
            row['原文定位'] = focus
        if body and (kind := publication_gap(question, page)):
            row['来源限制'] = f'仅供参考，不能归为指定{kind}的原文。'
        if body and (elapsed := calendar_interval(question, [page['snippet']], calendar)):
            row['按本段时刻复算'] = elapsed
        evidence.append(json.dumps(row, ensure_ascii=False))
    return '\n'.join(f'[{index}] {item}' for index, item in enumerate(evidence, 1))


def _citable_text(chunk, record=None):
    if not record:
        return chunk.text
    if (getattr(chunk, 'table_data', None) or {}).get('kind') in ('xlsx_rows', 'xls_rows'):
        return record_view(chunk, record)
    return rule_view(chunk, record.rule)


def calculation_sources(chunks, record):
    if not record:
        return chunks
    excerpts = []
    for chunk in chunks:
        if (getattr(chunk, 'table_data', None) or {}).get('kind') in ('xlsx_rows', 'xls_rows'):
            row = record_view(chunk, record)
            text = '\n'.join(
                f"{row['工作表']}!{cell['cell']} {' / '.join(cell['headers'])}：{cell['value']}"
                + (f"（{cell['format']}）" if 'format' in cell else '')
                for cell in row['单元格']) if row else ''
        else:
            text = rule_view(chunk, record.rule)
        excerpts.append(SimpleNamespace(text=text))
    return excerpts


def cited_prompt(question, chunks, memory=(), web=(), *, record=None, citations=(), allow_uncited=False,
                 final_summary=False):
    evidence = _numbered_evidence(chunks, web, record=record, citations=citations, question=question)
    return answers.cited_prompt(question, evidence, memory, web=bool(web), record=bool(record),
                                allow_uncited=allow_uncited, assistant=_ASSISTANT, final_summary=final_summary)


def direct_prompt(question, memory=(), *, allow_general=False, worksheet=False):
    return answers.direct_prompt(question, memory, allow_general=allow_general, assistant=_ASSISTANT, worksheet=worksheet)


def render_mixed_answer(raw, chunks, web=(), *, record=None, business=True, excerpts_only=False):
    """Attach citation markers only to verified verbatim excerpts, then number as usual."""
    sources = [_citable_text(chunk, record) for chunk in chunks] + [item['snippet'] for item in web]
    return answers.render_mixed_answer(raw, sources, business=business, excerpts_only=excerpts_only,
                                       web_urls=(item['url'] for item in web if item.get('url')) if web else None)


def calculation_requested(question):
    """Actual numeric substitution requests, not standard IDs or formula explanations."""
    if not isinstance(question, str):
        return False
    question = re.sub(r'(?:GB(?:\s*/\s*T)?|SY\s*/?\s*T|SYT)\s*\d+(?:\.\d+)*(?:\s*[—–−-]\s*\d{4})?',
                      '', question, flags=re.IGNORECASE)
    question = re.sub(r'第?\s*\d+(?:\.\d+)+\s*条|(?:19|20)\d{2}年(?:度)?', '', question)
    question = re.sub(r'(?<![A-Za-z0-9.])[A-Z]\.\d+(?:\.\d+)*(?![\d.])', '', question)
    if not re.search(r'\d', question):
        return False
    for clause in re.split(r'[。！？；;]|但(?:是)?|不过|然而', question):
        if re.search(r'无需计算|不用(?:代入)?计算|不要计算|不必计算|只解释|只说明公式', clause):
            continue
        topic = clause
        if (re.search(r'公式|原式|表达式|关系式|方法', topic) and re.search(r'是什么|怎样|怎么|如何|说明|解释', topic)
                and not re.search(r'代入|算出|求(?:出|得)?|分别|给出.{0,8}结果', topic)):
            continue
        intent = re.search(r'计算(?!机)|算(?:出|全线|均值|平均|结果|一下)|求(?:出|得)?(?:均值|平均|总和|合计)|求\s*[\d(.+-]', topic)
        if intent:
            return True
    return False


def calculation_prompt(question, chunks, memory=(), web=(), *, record=None, citations=()):
    evidence = _numbered_evidence(chunks, record=record, citations=citations)
    return answers.calculation_prompt(question, evidence, memory)
