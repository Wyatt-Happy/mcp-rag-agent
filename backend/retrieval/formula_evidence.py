"""Navigate actual indexed formula sources; no model calls or business equations."""
import re
import unicodedata
from .query_focus import query_standard_identities, section_standard_identities, standard_matches


def formula_question(question):
    return bool(re.search(r'算法|公式|原式|表达式|关系式|式号|计算(?!机)|算(?:一下|出|这|我|该)', question)
                or formula_numbers(question))


def has_formula(row):
    return getattr(row, 'content_kind', '') == 'formula' or any(
        source.get('latex') for source in getattr(row, 'locator', {}).get('formula_sources', ()))


def formula_numbers(question):
    return set(re.findall(r'(?<![A-Za-z0-9.])([A-Z]\.\d+(?:\.\d+)*)(?![\d.])',
                          unicodedata.normalize('NFKC', question)))


def matches_formula_number(row, numbers):
    text = unicodedata.normalize('NFKC', row.text)
    return has_formula(row) and any(re.search(r'(?<![A-Za-z0-9.])' + re.escape(number) + r'(?![\d.])', text)
                                    for number in numbers)


def prioritize_formula_numbers(rows, question):
    numbers = formula_numbers(question)
    rows = sorted(rows, key=lambda row: not matches_formula_number(row, numbers)) if numbers else rows
    if len(query_standard_identities(question)) < 2 or not formula_question(question):
        return rows
    groups = {}
    for row in rows:
        groups.setdefault((row.version_id, tuple(row.section_path)), []).append(row)
    # Already-recalled source sections share slots for an explicit comparison;
    # no unreturned section is fabricated just to fill a diversity quota.
    return [group[index] for index in range(max((len(group) for group in groups.values()), default=0))
            for group in groups.values() if index < len(group)]


def section_scope(question, rows):
    rows = list(rows)
    requested = query_standard_identities(question)
    if not requested:
        return rows
    decisions, classified = {}, []
    for row in rows:
        path = tuple(part for part in getattr(row, 'section_path', ()) or () if isinstance(part, str))
        if path not in decisions:
            identities = section_standard_identities(path)
            decisions[path] = (bool(identities), any(
                standard_matches(ref, identity) for ref in requested for identity in identities))
        classified.append((row, *decisions[path]))
    matched_versions = {row.version_id for row, _, matches in classified if matches}
    # Keep the caller's file-level scope when no internal identity was found.
    return [row for row, has_identity, matches in classified
            if matches or not has_identity and row.version_id not in matched_versions]


def requested_definition(seed, following, question):
    if not has_formula(seed) or not has_formula(following):
        return False
    symbols = set(re.findall(r'(?<![A-Za-z])[A-Za-z]{1,4}(?![A-Za-z])', question))
    for symbol in symbols:
        spaced = r'\s*'.join(re.escape(char) for char in symbol)
        if re.search(r'(?<![A-Za-z])' + spaced + r'(?![A-Za-z])', seed.text) and re.search(
                r'^\s*\$*\s*' + spaced + r'\s*(?:\$*\s*)?=', following.text):
            return True
    return False


def source_registry(rows):
    registry, sections = {}, {}
    for row in rows:
        if row.version_id not in registry:
            version = row.version
            registry[row.version_id] = {'version_id': row.version_id, 'name': version.document.name,
                'standard_number': version.standard_number or version.document.standard_number}
            sections[row.version_id] = {}
        sections[row.version_id].update(dict.fromkeys(
            part for part in getattr(row, 'section_path', ()) or () if isinstance(part, str)))
    standard_parts = {part for part in set().union(*sections.values()) if section_standard_identities([part])}
    for version_id, parts in sections.items():
        registry[version_id]['section_standards'] = [part for part in parts if part in standard_parts]
    return list(registry.values())


def expand_formula_candidates(question, scored, permitted, groups, *, added=0):
    if not formula_question(question) or added >= 40:
        return scored, {}, ()
    rows = section_scope(question, permitted.values())
    allowed = {row.pk: row for row in rows}
    positions = {}
    for row in rows:
        key = (row.version_id, row.parse_artifact_id, row.ordinal)
        positions[key] = row if key not in positions else None
    result, admitted, proofs = [item for item in scored if item[1].pk in allowed], {}, set()
    present = {row.pk for _, row in scored}
    seeds = [item for item in scored[:12] if item[1].pk in allowed]
    target_numbers = formula_numbers(question)
    windows, scopes = [], set()
    for score, seed in seeds:
        if (not seed.parse_artifact_id or not seed.section_path
                or any(re.search(r'目录|目次|contents', part, re.I) for part in seed.section_path)
                or not (has_formula(seed) or seed.content_kind == 'heading'
                        or re.search(r'算法|公式|计算式|见式|式中', seed.text))):
            continue
        scope = (seed.version_id, seed.parse_artifact_id, tuple(seed.section_path))
        if scope in scopes and not has_formula(seed):
            continue
        scopes.add(scope)
        local = []
        # Contiguous immutable positions in one actual section; unknown gaps do
        # not justify skipping to later material or another parsed artifact.
        for offset in range(1, 33):
            following = positions.get((seed.version_id, seed.parse_artifact_id, seed.ordinal + offset))
            if (following is None or following.section_path != seed.section_path
                    or following.content_kind in {'header', 'footer', 'heading', 'page_number'}):
                break
            local.append(following)
        formulas = [row for row in local if has_formula(row)]
        formulas.sort(key=lambda row: not matches_formula_number(row, target_numbers))
        preferred = formulas + [row for row in local if not has_formula(row) and any(
            abs(row.ordinal - formula.ordinal) <= 1 for formula in formulas)]
        windows.append((score, seed, preferred, local))
        # If the recalled source itself is a formula, retain a user's explicitly
        # requested immediate symbol definition as an atomic independent pair.
        for first in [seed, *formulas]:
            following = positions.get((first.version_id, first.parse_artifact_id, first.ordinal + 1))
            if (following is None or following.section_path != first.section_path
                    or not requested_definition(first, following, question)):
                continue
            ids = (first.pk, following.pk)
            if any(pk in groups or pk in admitted for pk in ids):
                continue
            missing = [row for row in (first, following) if row.pk not in present]
            if added + len(missing) > 40:
                continue
            result.extend([score, row] for row in missing)
            present.update(row.pk for row in missing)
            added += len(missing)
            admitted.update((pk, ids) for pk in ids)
            proofs.update((seed.pk, *ids))
            proofs.update(row.pk for row in local if row.ordinal <= following.ordinal)
    # Different standard sections share the existing addition cap fairly.
    for index in range(max((len(window[2]) for window in windows), default=0)):
        for score, seed, preferred, corridor in windows:
            if index >= len(preferred) or added >= 40:
                continue
            row = preferred[index]
            proofs.add(seed.pk)
            if row.pk not in present:
                result.append([score, row]); present.add(row.pk); added += 1
            proofs.add(row.pk)
            # The continuous source corridor is part of the navigation proof:
            # revoking/moving an intermediate block must invalidate its relation.
            proofs.update(item.pk for item in corridor if item.ordinal <= row.ordinal)
    # Put a specifically requested formula before its navigation seed for the
    # common global rerank budget; scores themselves are never fabricated.
    result.sort(key=lambda item: not matches_formula_number(item[1], target_numbers))
    return result, admitted, tuple(sorted(proofs))
