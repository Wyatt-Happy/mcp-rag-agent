"""Host bindings for the comparison engine and legacy request compatibility."""
import re

from agent_runtime import workspace_compare
from conversation.answer_generation import bound_pdf_page_ranges

MAX_RESPONSE_BYTES = workspace_compare.MAX_RESPONSE_BYTES
CLASSIFICATIONS = workspace_compare.CLASSIFICATIONS
comparison_prompt = workspace_compare.comparison_prompt
parse_comparison = workspace_compare.parse_comparison
render_comparison = workspace_compare.render_comparison


def prepare_comparison(question, chunks, *, citations):
    return workspace_compare.prepare_comparison(question, chunks, citations=citations, page_ranges=bound_pdf_page_ranges)


def comparison_scope(prepared, chunks):
    if len(prepared['version_ids']) <= 2:
        return None
    by_version = {chunk.version_id: chunk for chunk in chunks}

    def describe_version(version_id):
        version = by_version[version_id].version
        return version.document.name, version.version

    return workspace_compare.comparison_scope(prepared, describe_version=describe_version)


def comparison_clarification(prepared, chunks):
    """Compatibility only for historical plans with explicit missing-condition markers."""
    scope = comparison_scope(prepared, chunks)
    if scope is not None:
        return scope
    if len(prepared['version_ids']) == 2:
        # A declared missing user criterion cannot be inferred from a document.
        # Ordinary pressure/temperature questions are not forced into this path.
        missing = re.search(r'(?:^|[，,；;。\n])\s*(?:本次比较的?)?(工况|适用日期|地区|用途)'
                            r'\s*[:：]?\s*(?:尚未提供|未提供|待补充|待确认|未指定|未明确|不详|未知)'
                            r'\s*[。；;]?\s*$', prepared['question'])
        if missing is not None:
            condition = missing.group(1)
            return {'kind': 'missing_condition', 'question': f'请补充本次比较所需的{condition}。此补充只用于本次比较，不作为资料事实。',
                    'options': [], 'selection_min': 0, 'selection_max': 0}
    return None
