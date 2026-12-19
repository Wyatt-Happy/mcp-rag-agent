"""Resolve a keyed spreadsheet record and a cited document as independent sources."""
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePath
import re
import unicodedata
from time import monotonic

from .query_focus import query_clause_numbers, query_document_focus, source_query_text


_ID = re.compile(r'(流水号|登记号|记录号|工单号|单号|批号|序号|编号|编码|档号|工号|货号|料号|条码|记录ID)'
                 r'\s*(?:为|是|等于)?\s*[:：=#]?\s*(?=[A-Za-z0-9._/-]*\d)'
                 r'([A-Za-z0-9]+(?:[-._/][A-Za-z0-9]+)*)(?![A-Za-z0-9._/-])', re.I)
_LEDGER = re.compile(r'台[账帐]|明细|清单|登记|[工表]作?[表簿]|账册|记录|表格|表中|表内|表里|名册|\.xlsx?\b|excel', re.I)
_RULE = re.compile(r'规[章定则程范]|标准|制度|办法|细则|守则|条例|导则|条款|第\s*[\d.一二三四五六七八九十]+\s*[条章节]|指引|指南|手册|政策|《')
_YEAR = re.compile(r'(?<![A-Za-z0-9])((?:19|20)\d{2})(?![A-Za-z0-9])(?:年(?:度)?|版)?')
_CELL = re.compile(r'([A-Z]{1,3})([1-9]\d{0,6})\Z')
_SPLIT = re.compile(r'[,，;；。！？!?\n]|(?=参照|依照|根据|依据|(?<!依)按照|对照|另外|另按|另查|再按|并按|结合|按《)')
_NEG = re.compile(r'不是|而非|排除|除去|不(?:需要|要|必|再)?(?:查|看|用|采用|参考|引用|使用|考虑)')
_PARALLEL = re.compile(r'^\s*(?:和|与|、|及|或|到|至)\s*[A-Za-z]*[-_]?\d', re.I)
_BOOK = re.compile(r'\.xlsx?$', re.I)


def _norm(value):
    return unicodedata.normalize('NFKC', str(value)).strip().casefold()


def _plain(text):
    return re.sub(r'[\W_]+', '', _norm(text))


@dataclass(frozen=True)
class RecordQuery:
    ledger: str
    rule: str
    label: str
    value: str


def record_query(question):
    """Only dispatch a single named record. Ordinary RAG and bulk tasks retain their route."""
    if not isinstance(question, str) or len(question) > 4000 or '\n' in question:
        return None
    question = source_query_text(question)
    keys = list(_ID.finditer(question))
    if len(keys) != 1 or _PARALLEL.search(question[keys[0].end():]):
        return None
    key = keys[0]
    if not (_LEDGER.search(question) or key[1] in {'流水号', '登记号', '工单号', '单号', '批号', '条码'}):
        return None
    sides = {'ledger': [], 'rule': []}
    side = 'ledger'
    for part in filter(None, _SPLIT.split(question)):
        if _NEG.search(part):
            # "不查规定" is a request for the table alone. Do not reinterpret
            # a complex exclusion as permission to choose the excluded edition.
            if re.fullmatch(r'\s*不(?:需要|要|必|再)?(?:查|看|用)(?:规定|规则|制度|条款)\s*', part):
                continue
            return None
        if _ID.search(part) or _LEDGER.search(part):
            side = 'ledger'
        elif _RULE.search(part):
            side = 'rule'
        sides[side].append(part)
    return RecordQuery(' '.join(sides['ledger']), ' '.join(sides['rule']), _norm(key[1]), _norm(key[2]))


def _source_id(text, registry, *, ledger):
    candidates = [row for row in registry if bool(_BOOK.search(row['name'])) == ledger]
    if not text or not candidates:
        return None
    years = set(_YEAR.findall(text))
    dated = [row for row in candidates if not years or years <= set(_YEAR.findall(
        row['name'] + ' ' + (row.get('standard_number') or '')))]
    focus = query_document_focus(text, registry)
    if focus['version_ids'] is not None:
        if len(focus['version_ids']) != 1:
            return None
        candidates = [row for row in candidates if row['version_id'] in focus['version_ids']]
    else:
        if ledger:
            question = _plain(text)
            # A bare shared stem does not identify the source format.
            if any(_plain(PurePath(row['name']).stem) in question
                   for row in registry if not _BOOK.search(row['name']) and len(_plain(PurePath(row['name']).stem)) >= 3):
                return None
        # Only use names attested in authorized metadata; match an explicit
        # identity before filtering editions so a missing year cannot switch files.
        question = _plain(_YEAR.sub('', text))
        scored = []
        for row in candidates:
            stem = PurePath(row['name']).stem
            stem_without_year = _YEAR.sub(' ', stem)
            names = [_plain(stem_without_year)]
            if ledger:
                # A filename often ends in "领料台账"; the identifying prefix
                # (site, team, shop) survives reordered or omitted generic words.
                parts = re.split(r'[\s_.；;：:（）()\-]+', stem_without_year)
                names += [_plain(p) for p in parts if not _LEDGER.search(p) and not re.fullmatch(r'附件\d*', p)]
            score = max((len(n) for n in names if len(n) >= 2 and n in question and not _LEDGER.fullmatch(n)), default=0)
            scored.append((row, score))
        top = max((score for _, score in scored), default=0)
        candidates = [row for row, score in scored if score == top and score]
    hits = {row['version_id'] for row in candidates} & {row['version_id'] for row in dated}
    return next(iter(hits)) if len(hits) == 1 else None


def _rows(chunk, record):
    data = getattr(chunk, 'table_data', None) or {}
    if data.get('kind') not in ('xlsx_rows', 'xls_rows') or not isinstance(data.get('sheet'), str):
        return {}
    sheet = data['sheet']
    headers = {c.get('cell'): c.get('value') for c in data.get('header_cells', ())
               if isinstance(c, dict) and c.get('sheet', sheet) == sheet and c.get('value') is not None}
    grouped = defaultdict(list)
    for c in data.get('cells', ()):
        if (not isinstance(c, dict) or c.get('sheet') != sheet or c.get('value') is None
                or c.get('formula') is not None or c.get('value_status', 'literal') != 'literal'
                or any(c.get(k) for k in ('row_hidden', 'column_hidden', 'sheet_hidden'))
                or c.get('data_type') in {'d', 'e'}):
            continue
        addr = _CELL.fullmatch(str(c.get('cell', '')))
        refs = c.get('header_refs') or ()
        if addr and not refs and data.get('header_status') == 'declared':
            refs = [ref for ref in headers if isinstance(ref, str) and (h := _CELL.fullmatch(ref))
                    and h[1] == addr[1] and int(h[2]) < int(addr[2])]
        if not addr or not isinstance(refs, (list, tuple)) or not refs or not all(isinstance(r, str) and r in headers for r in refs):
            continue
        grouped[int(addr[2])].append({'cell': addr[0], 'headers': [str(headers[r]) for r in refs],
                                      'value': str(c['value']), **({'format': '原始值，显示格式未核验'}
                                      if c.get('number_format', {}).get('status') in {'unverified', 'unresolved'} else {})})
    return {(chunk.version_id, sheet, row): cells for row, cells in grouped.items()
            if sum(_norm(c['headers'][-1]).endswith(record.label) and _norm(c['value']) == record.value for c in cells) == 1}


def record_scope(chunks, record):
    """Inspect all admitted rows in the selected workbook, before engine top-k."""
    identities, matches = set(), {}
    for pk, chunk in chunks.items():
        found = _rows(chunk, record)
        if found:
            matches[pk] = chunk
            identities.update(found)
            if len(identities) > 1:
                return {}
    return matches


def record_view(chunk, record):
    matches = _rows(chunk, record)
    if len(matches) != 1:
        return None
    (_, sheet, row), cells = next(iter(matches.items()))
    return {'工作表': sheet, '物理行': row, '单元格': cells}


_ANCHOR = re.compile(r'^\s*(?:第\s*)?(\d{1,3}(?:\.\d{1,3}){1,5})(?![.\d])\s*(?:[条款节][：:]?)?')
_ARTICLE = re.compile(r'^\s*第\s*\d{1,3}(?:\.\d{1,3}){1,5}\s*[条款节](?=\s|[:：]|$)')
_CONTENTS = re.compile(r'目\s*[录次]|(?:table of )?contents', re.I)
_LEADER = re.compile(r'\.{2,}|…|⋯')


def rule_view(chunk, text, *, require_article=False):
    anchors = query_clause_numbers(text)
    if not anchors:
        return chunk.text
    section = getattr(chunk, 'section_path', ()) or ()
    body = chunk.text.splitlines()
    if (any(_CONTENTS.search(part) for part in section)
            or any(_CONTENTS.fullmatch(line.strip()) for line in body)):
        return ''
    def covered(number):
        return any(number == n or number.startswith(n + '.') for n in anchors)
    in_clause = not require_article and any(covered(m[1]) for value in section if (m := _ANCHOR.match(value)))
    lines = []
    for line in body:
        if m := _ANCHOR.match(line):
            labelled = bool(_ARTICLE.match(line))
            in_clause = (covered(m[1]) and not _LEADER.search(line)
                         and (labelled or not require_article and not line.lstrip().startswith('第')))
        if in_clause and not _LEADER.search(line):
            lines.append(line)
    return '\n'.join(lines).strip()


def record_workbook_version(record, registry):
    """Require one workbook supported by the caller's current QA metadata."""
    return _source_id(record.ledger, registry, ledger=True)


def search_record(user, record, registry, fanout, **options):
    """Both lookups share the original caller scope, authorization checks and deadline."""
    expected = options['knowledge_base_ids']
    deadline = monotonic() + options['total_timeout_seconds']
    results, seen = [], set()
    for kind, text in (('ledger', record.ledger), ('rule', record.rule)):
        version = record_workbook_version(record, registry) if kind == 'ledger' else _source_id(
            text, registry, ledger=False)
        if version is None:
            continue
        remaining = deadline - monotonic()
        if remaining <= 0 or options['cancelled'].is_set():
            raise RuntimeError('retrieval_incomplete')
        kwargs = {**options, 'document_focus_ids': [version], 'total_timeout_seconds': remaining}
        if kind == 'ledger':
            kwargs['_workbook_record'] = record
        elif query_clause_numbers(text):
            kwargs['_workbook_rule'] = True
        side = fanout(user, text, **kwargs)
        if not side['complete'] or side['failed_branches'] or side['authorized_knowledge_base_ids'] != expected:
            raise RuntimeError('retrieval_incomplete')
        for chunk in side['results']:
            if chunk.version_id != version:
                raise RuntimeError('retrieval_source_changed')
            if (chunk.pk in seen or kind == 'ledger' and not record_view(chunk, record)
                    or kind == 'rule' and not rule_view(chunk, text)):
                continue
            results.append(chunk)
            seen.add(chunk.pk)
            if kind == 'ledger':
                break  # overlapping chunks can contain the same physical row
    return {'results': results[:options['limit']], 'complete': True,
            'failed_branches': [], 'authorized_knowledge_base_ids': expected}
