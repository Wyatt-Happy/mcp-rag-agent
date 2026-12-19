"""Resolve named document identities before semantic search; no ranking or ACLs."""
import re
import unicodedata

_NUMBER = r'\d{3,6}(?:\.\d{1,3})?'
_PREFIX = r'(?:(?:GB|SY|HG|SH|NB|JB|JT|DL)(?:\s*/\s*T|T)?|ISO|IEC|API|ASME|DIN|EN|JJG)'
_STANDARD = re.compile(r'(?<![A-Z0-9])(?P<prefix>' + _PREFIX + r')\s*[+_ -]?\s*(?P<number>'
                       + _NUMBER + r')(?:\s*-\s*(?P<year>\d+(?:\.\d+)*))?(?![\d.]|\s*-\s*\d)')
_REVERSED = re.compile(r'(?<![\d.])(?P<number>' + _NUMBER + r')\s*-\s*(?P<year>(?:19|20)\d{2})'
                      r'[-_ +]+(?P<prefix>GB(?:/T)?|GBT|SY(?:/T)?|SYT)(?![A-Z])')
_FILE_SUFFIX = re.compile(r'\.(?:PDF|DOCX?|XLSX?|TXT|MD)(?![A-Z0-9_.])')
_OUTPUT_PREFIX = re.compile(r'(?:^|[，,；;。！？!?\n])\s*(?:请)?(?:并)?(?:用|以|按|按照|采用)\s*[^，,；;。！？!?\n《》]{0,48}?(?:显示|展示|输出|呈现|列出)(?:为)?')


def _normal(value):
    return unicodedata.normalize('NFKC', value).upper().translate(str.maketrans({char: '-' for char in '—–−‐‒－﹣'}))


def _prefix(value):
    return {'GBT': 'GB/T', 'SYT': 'SY/T'}.get(re.sub(r'\s+', '', value), re.sub(r'\s+', '', value))


def _identity(match):
    return _prefix(match['prefix']), match['number'], match['year']


def section_standard_identities(section):
    """Only a section's own identity, never a standard mentioned in body prose."""
    found = set()
    for part in section or ():
        if not isinstance(part, str):
            continue
        text = _normal(part)
        for match in _STANDARD.finditer(text):
            if re.fullmatch(r'\s*(?:\d+(?:\.\d+)*\s+)?', text[:match.start()]):
                found.add(_identity(match))
    return found


def query_standard_identities(question):
    return {_identity(match) for match in _STANDARD.finditer(_normal(question))}


def standard_matches(requested, identity):
    return (requested[1] == identity[1] and (requested[2] is None or requested[2] == identity[2])
            and (requested[0] == identity[0] or {requested[0], identity[0]} == {'GB', 'GB/T'}))


def query_clause_numbers(question):
    """Only explicit clause references, never decimal quantities or substrings."""
    number = r'\d{1,3}(?:\.\d{1,3}){1,5}'
    text = _normal(question)
    patterns = (r'(?<![\d.])(?:第\s*)?(' + number + r')(?![\d.])\s*[条节款]',
                r'[“"「『]\s*(' + number + r')\s*[”"」』](?=\s*(?:这(?:一)?[条节款]|[条节款]))')
    found = {match[1] for pattern in patterns for match in re.finditer(pattern, text)}
    # A parent section already covers an explicitly requested descendant.
    return tuple(sorted(value for value in found
                        if not any(value.startswith(parent + '.') for parent in found - {value})))


def source_query_text(question):
    """Remove presentation instructions from source detection, not from the answer goal."""
    def trim(match):
        phrase = _normal(match[0])
        if not _FILE_SUFFIX.search(phrase) and re.search(r'表格|EXCEL|MARKDOWN|格式|简表', phrase):
            return ' '
        return match[0]
    return _OUTPUT_PREFIX.sub(trim, question)


def _filename_mentions(text, registry):
    """Match complete known names and detect explicit unresolved extensions."""
    titles = list(re.finditer(r'《([^》]+)》', text))
    quoted = {index for title in titles for index in range(*title.span())}
    files = {}
    for row in registry:
        name = _normal(row['name'])
        if not name or not _FILE_SUFFIX.search(name):
            continue
        pattern = r'(?<![A-Z0-9_.])' + re.escape(name) + r'(?![A-Z0-9_.])'
        for match in re.finditer(pattern, text):
            before = text[:match.start()]
            # A known short name must not stand in for a different full name
            # in scripts without word separators (e.g. 旧手册.pdf vs 手册.pdf).
            if match.start() not in quoted and (not before or not re.search(r'[\u3400-\u9fff]$', before)
                    or re.search(r'(?:[查询阅看自从在按用对与和及]|根据|依据|比较|对比|读取)$', before)):
                files.setdefault(match.span(), set()).add(row['version_id'])
    # A valid complete name can include another name as a suffix. The longer
    # span says exactly which file was requested.
    files = {span: ids for span, ids in files.items() if not any(
        other != span and other[0] <= span[0] and span[1] <= other[1] for other in files)}
    unresolved = any(match.start() not in quoted and not any(
        start <= match.start() and match.end() <= end for start, end in files)
        for match in _FILE_SUFFIX.finditer(text))
    return titles, files, unresolved


def query_document_focus(question, registry):
    """Narrow a current caller-supplied registry; never choose a latest edition.

    Filenames identify uploaded documents, not legal force. Unrecognized explicit
    identities fail closed; general questions retain the caller's existing scope.
    """
    source_question = source_query_text(question)
    normalized = [_normal(char) for char in source_question]
    text = ''.join(normalized)
    positions = [index for index, value in enumerate(normalized) for _ in value]
    titles, files, missing_file = _filename_mentions(text, registry)
    base = {'query': question, 'version_ids': None, 'mode': 'general'}
    spans = [*files, *(title.span() for title in titles)]
    mentions = [m for m in _STANDARD.finditer(text)
                if not any(start <= m.start() and m.end() <= end for start, end in spans)]
    if missing_file or any(len(ids) != 1 for ids in files.values()):
        return {**base, 'version_ids': [], 'mode': 'unresolved'}
    if not mentions and not titles and not files:
        if re.search(r'(?<![A-Z])(?:GB|SY)(?:\s*/\s*T|T)?[\s+_-]*\d', text):
            return {**base, 'version_ids': [], 'mode': 'unresolved'}
        return base
    if len(mentions) + len(titles) + len(files) > 8:
        return {**base, 'version_ids': [], 'mode': 'unresolved'}
    selected = {value for ids in files.values() for value in ids}
    removed, internal = list(files), set()
    for mention in mentions:
        prefix, number, year = _identity(mention)
        if year is None and re.match(r'\s*[:：/]\s*\d', text[mention.end():]):
            return {**base, 'version_ids': [], 'mode': 'unresolved'}
        hits = []
        for row in registry:
            identities = [_identity(match) for match in _STANDARD.finditer(_normal(row['name']))]
            identities += [_identity(match) for match in _REVERSED.finditer(_normal(row['name']))]
            standard_number = row.get('standard_number')
            if standard_number:
                identities += [_identity(match) for match in _STANDARD.finditer(_normal(standard_number))]
            if any(code == number and (year is None or edition == year)
                   and (family == prefix or {family, prefix} == {'GB', 'GB/T'}) for family, code, edition in identities):
                hits.append(row['version_id'])
        if not hits:
            hits = [row['version_id'] for row in registry if any(
                standard_matches((prefix, number, year), identity)
                for identity in section_standard_identities(row.get('section_standards', ())))]
            if hits:
                internal.add((prefix, number, year))
        if len(set(hits)) != 1:
            return {**base, 'version_ids': [], 'mode': 'unresolved'}
        selected.update(hits)
        removed.append(mention.span())
    for title in titles:
        value = re.sub(r'\s+', '', title[1])
        names = [(re.sub(r'\s+', '', _normal(row['name'])), row['version_id']) for row in registry]
        hits = [version for name, version in names if value and name == value]
        if not hits and not _FILE_SUFFIX.search(value):
            hits = [version for name, version in names
                    if _FILE_SUFFIX.split(name, maxsplit=1)[0] == value and value]
            if not hits and len(value) >= 6:
                hits = [version for name, version in names if value in name]
        if len(set(hits)) != 1:
            return {**base, 'version_ids': [], 'mode': 'unresolved'}
        selected.update(hits)
        removed.append(title.span())
    # Preserve the original topic and negation; resolved identity is scope, not
    # an inferred answer hint. Normalization preserves the original characters.
    removed_positions = {positions[index] for start, end in removed for index in range(start, end)}
    focused = ''.join(char for index, char in enumerate(source_question) if index not in removed_positions)
    # A complete "look up <identity>, summarize <topic>" wrapper adds no topic.
    focused = re.sub(r'^\s*(?:请\s*)?(?:查找|查阅|检索)\s*[，,]\s*(?:并\s*)?(?:说明|简述|概述)\s*', '', focused)
    focused = re.sub(r'^\s*(?:按|根据|依据|比较|对比)?\s*[与和、,，:：]*\s*', '', focused)
    focused = re.sub(r'[ \t]+', ' ', focused).strip()
    # Filename-only requests still need their identity for retrieval.
    if len(re.sub(r'[\W_]', '', focused)) < 3:
        focused = question
    result = {'query': question if internal else focused, 'version_ids': sorted(selected), 'mode': 'explicit'}
    if internal:
        # A compilation file has multiple internal standards. Retain their scope
        # through split tasks; a file ID alone cannot distinguish those sections.
        result['section_focus'] = sorted(''.join((prefix, ' ', number, '-' + year if year else ''))
                                         for prefix, number, year in internal)
    return result
