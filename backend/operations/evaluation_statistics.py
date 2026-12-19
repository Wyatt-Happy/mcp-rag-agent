"""Bounded statistics over sources supplied by a trusted resolver.

This pure module is not an authorization boundary. Production callers must
use evaluation_reports, which resolves current managed sources from the DB.
An authorized flag here is a resolver assertion, never caller authority.
"""
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import random
import statistics
import unicodedata

from .evaluation import MetricThreshold, _SHA256


SUBSETS = frozenset(('overall', 'permission', 'format_pdf', 'format_word', 'format_excel',
                     'scan_low', 'identifiers', 'numbers', 'units', 'applicability',
                     'no_answer', 'version_conflict'))
ENGINEERING_SUBSETS = frozenset(('numbers', 'units', 'applicability'))
SAFETY_FAILURES = frozenset(('leakage', 'fabricated_citation', 'mandatory_standard_misapplied'))
_SOURCE_FIELDS = frozenset(('sample_id', 'document_id', 'document_version_id', 'source_sha256',
                           'document_family', 'split', 'policy_version', 'authorized', 'subsets'))
_RUN_FIELDS = frozenset(('dataset_fingerprint', 'conditions_fingerprint', 'metric_version',
                        'label_protocol_version', 'configuration', 'rows'))


def _bounded_integer(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def _bounded_text(value, maximum=256):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= maximum


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class ComparisonPlan:
    seed: int
    metric_name: str
    requirements: tuple[MetricThreshold, ...]
    experiment_variables: tuple[str, ...] = ()
    engineering_subsets: tuple[str, ...] = ()
    resamples: int = 2000
    minimum_samples: int = 30
    minimum_families: int = 2
    max_interval_width: float = .15
    max_draws: int = 10_000_000

    def __post_init__(self):
        for name in ('requirements', 'experiment_variables', 'engineering_subsets'):
            value = getattr(self, name)
            if not isinstance(value, (tuple, list)):
                raise ValueError('Invalid comparison plan sequence')
            object.__setattr__(self, name, tuple(value))
        if (not _bounded_integer(self.seed, 0, 2**32 - 1)
                or self.metric_name not in ('domain_accuracy', 'refusal_accuracy',
                                           'citation_accuracy', 'general_accuracy')
                or not _bounded_integer(self.resamples, 2000, 10000)
                or not _bounded_integer(self.minimum_samples, 30, 10000)
                or not _bounded_integer(self.minimum_families, 2, 10000)
                or not _bounded_integer(self.max_draws, 1, 50_000_000)
                or type(self.max_interval_width) not in (float, int)
                or not math.isfinite(self.max_interval_width) or not 0 < self.max_interval_width <= .5
                or not self.requirements or len(self.requirements) > len(SUBSETS)
                or any(not isinstance(item, MetricThreshold) or item.name not in SUBSETS
                       for item in self.requirements)):
            raise ValueError('Invalid comparison plan')
        names = [item.name for item in self.requirements]
        if (len(set(names)) != len(names) or 'overall' not in names
                or any(not _bounded_text(name, 64) for name in self.experiment_variables)
                or len(set(self.experiment_variables)) != len(self.experiment_variables)
                or len(self.experiment_variables) > 32
                or any(not isinstance(name, str) or name not in SUBSETS - {'overall'}
                       for name in self.engineering_subsets)
                or len(set(self.engineering_subsets)) != len(self.engineering_subsets)
                or not set(self.engineering_subsets) <= set(names)):
            raise ValueError('Invalid comparison plan subsets or variables')


def _resolve_clusters(sources, declared):
    if not isinstance(sources, (tuple, list)) or not 1 <= len(sources) <= 10000:
        raise ValueError('Invalid source count')
    rows, parent, owners = {}, {}, {}

    def root(sample_id):
        while parent[sample_id] != sample_id:
            parent[sample_id] = parent[parent[sample_id]]
            sample_id = parent[sample_id]
        return sample_id

    for row in sources:
        if not isinstance(row, dict) or row.keys() != _SOURCE_FIELDS:
            raise ValueError('Invalid source fields')
        if row['authorized'] is not True:
            raise PermissionError('Source resolver did not authorize the sample')
        if (any(not _bounded_integer(row[name], 1, 2**63 - 1) for name in
                ('sample_id', 'document_id', 'document_version_id', 'policy_version'))
                or not _bounded_text(row['document_family'])
                or not isinstance(row['source_sha256'], str) or not _SHA256.fullmatch(row['source_sha256'])
                or row['split'] not in ('train', 'validation', 'test')
                or not isinstance(row['subsets'], (list, tuple))
                or any(not isinstance(name, str) or name not in declared - {'overall'}
                       for name in row['subsets']) or len(set(row['subsets'])) != len(row['subsets'])):
            raise ValueError('Invalid source identity or undeclared subset')
        family = ''.join(character for character in unicodedata.normalize(
            'NFKC', row['document_family']).casefold() if character.isalnum())
        if not family or row['sample_id'] in rows:
            raise ValueError('Invalid or duplicate sample identity')
        sample_id = row['sample_id']
        rows[sample_id] = {**row, 'document_family': family,
                           'source_sha256': row['source_sha256'].lower(), 'subsets': sorted(row['subsets'])}
        parent[sample_id] = sample_id
        for key in (('family', family), ('document', row['document_id']),
                    ('sha256', row['source_sha256'].lower())):
            previous = owners.setdefault(key, sample_id)
            left, right = root(sample_id), root(previous)
            parent[max(left, right)] = min(left, right)
    groups = {}
    for sample_id in sorted(rows):
        groups.setdefault(root(sample_id), []).append(sample_id)
    if any(len({rows[sample_id]['split'] for sample_id in members}) != 1 for members in groups.values()):
        raise ValueError('Transitive source cluster crosses a dataset split')
    return rows, groups


def _validate_run(run, test_ids):
    if not isinstance(run, dict) or run.keys() != _RUN_FIELDS:
        raise ValueError('Invalid scored run fields')
    if (any(not isinstance(run[name], str) or not _SHA256.fullmatch(run[name])
            for name in ('dataset_fingerprint', 'conditions_fingerprint'))
            or run['metric_version'] != 'binary-correctness/v1'
            or not _bounded_text(run['label_protocol_version'])
            or not isinstance(run['configuration'], dict) or not 3 <= len(run['configuration']) <= 32
            or not {'model_version', 'code_revision', 'prompt_version'} <= run['configuration'].keys()
            or any(not _bounded_text(key, 64) or not _bounded_text(value)
                   for key, value in run['configuration'].items())
            or not isinstance(run['rows'], (tuple, list)) or len(run['rows']) != len(test_ids)):
        raise ValueError('Invalid scored run provenance or sample count')
    scores = {}
    for row in run['rows']:
        if (not isinstance(row, dict) or row.keys() != {'sample_id', 'correct', 'failures'}
                or not _bounded_integer(row['sample_id'], 1, 2**63 - 1)
                or row['sample_id'] not in test_ids or row['sample_id'] in scores
                or type(row['correct']) is not bool or not isinstance(row['failures'], (tuple, list))
                or any(not isinstance(event, str) or event not in SAFETY_FAILURES for event in row['failures'])
                or len(set(row['failures'])) != len(row['failures'])):
            raise ValueError('Invalid, duplicate, unpaired or forged score row')
        scores[row['sample_id']] = {**row, 'failures': sorted(row['failures'])}
    return scores


def _interval(values):
    if not values:
        return None
    quantiles = statistics.quantiles(values, n=40, method='inclusive')
    return [quantiles[0], quantiles[-1]]


def _subset_statistics(members, groups, baseline, candidate, plan, generator):
    selected = set(members)
    clusters = [sorted(selected.intersection(group)) for group in groups.values()]
    clusters = [group for group in clusters if group]
    counts = [(len(group), sum(baseline[sample_id]['correct'] for sample_id in group),
               sum(candidate[sample_id]['correct'] for sample_id in group)) for group in clusters]
    size, families = len(members), len(clusters)
    baseline_correct = sum(baseline[sample_id]['correct'] for sample_id in members)
    candidate_correct = sum(candidate[sample_id]['correct'] for sample_id in members)
    baseline_samples, candidate_samples, delta_samples = [], [], []
    if families:
        for _ in range(plan.resamples):
            draws = [counts[generator.randrange(families)] for _ in range(families)]
            denominator, left, right = map(sum, zip(*draws))
            baseline_samples.append(left / denominator)
            candidate_samples.append(right / denominator)
            delta_samples.append((right - left) / denominator)
    zero_upper = 1 - .05 ** (1 / families) if families and candidate_correct == size else None
    # A family event bound is not a per-question bound. Unequal family sizes
    # require conservative maximum-weight adjustment even for zero errors.
    sample_upper = min(1.0, zero_upper * families * max(row[0] for row in counts) / size) if zero_upper is not None else None
    return {'sample_count': size, 'family_count': families,
            'baseline': baseline_correct / size if size else None,
            'candidate': candidate_correct / size if size else None,
            'delta': (candidate_correct - baseline_correct) / size if size else None,
            'baseline_interval_95': _interval(baseline_samples),
            'candidate_interval_95': _interval(candidate_samples), 'delta_interval_95': _interval(delta_samples),
            'candidate_error_ids': [sample_id for sample_id in members if not candidate[sample_id]['correct']],
            'new_error_ids': [sample_id for sample_id in members
                              if baseline[sample_id]['correct'] and not candidate[sample_id]['correct']],
            'zero_error_family_upper_95': zero_upper, 'zero_error_sample_upper_95': sample_upper}


def compare_paired(sources, baseline, candidate, plan):
    """Compare paired binary outcomes; a passing statistic never authorizes release."""
    if not isinstance(plan, ComparisonPlan):
        raise ValueError('A validated comparison plan is required')
    thresholds = {item.name: item for item in plan.requirements}
    rows, groups = _resolve_clusters(sources, set(thresholds))
    test_ids = {sample_id for sample_id, row in rows.items() if row['split'] == 'test'}
    if not test_ids:
        raise ValueError('The final test split is empty')
    baseline_scores, candidate_scores = _validate_run(baseline, test_ids), _validate_run(candidate, test_ids)
    for name in ('dataset_fingerprint', 'conditions_fingerprint', 'metric_version', 'label_protocol_version'):
        if baseline[name] != candidate[name]:
            raise ValueError('Paired evaluation conditions do not match')
    configuration_keys = baseline['configuration'].keys() | candidate['configuration'].keys()
    changed = {key for key in configuration_keys if baseline['configuration'].get(key) != candidate['configuration'].get(key)}
    if changed != set(plan.experiment_variables):
        raise ValueError('Configuration changes do not match declared experiment variables')
    members_by_subset = {name: sorted(sample_id for sample_id in test_ids
                                     if name == 'overall' or name in rows[sample_id]['subsets'])
                         for name in sorted(thresholds)}
    cluster_by_sample = {sample_id: cluster_id for cluster_id, members in groups.items() for sample_id in members}
    draw_count = plan.resamples * sum(len({cluster_by_sample[sample_id] for sample_id in members})
                                      for members in members_by_subset.values())
    if draw_count > plan.max_draws:
        raise ValueError('Family bootstrap exceeds the computation budget')
    generator, failures, subsets = random.Random(plan.seed), [], {}
    for name, members in members_by_subset.items():
        result = _subset_statistics(members, groups, baseline_scores, candidate_scores, plan, generator)
        subsets[name] = result
        size = result['sample_count']
        if size < plan.minimum_samples:
            failures.append(f'insufficient_samples:{name}')
        if result['family_count'] < plan.minimum_families:
            failures.append(f'insufficient_families:{name}')
        if not size:
            continue
        threshold = thresholds[name]
        if ((threshold.minimum is not None and result['candidate'] < threshold.minimum)
                or (threshold.maximum is not None and result['candidate'] > threshold.maximum)):
            failures.append(f'absolute_threshold:{name}')
        if any(interval[1] - interval[0] > plan.max_interval_width for interval in
               (result['candidate_interval_95'], result['delta_interval_95'])):
            failures.append(f'wide_interval:{name}')
        if (threshold.minimum is not None and result['zero_error_sample_upper_95'] is not None
                and result['zero_error_sample_upper_95'] > 1 - threshold.minimum):
            failures.append(f'insufficient_zero_errors:{name}')
        if name in ENGINEERING_SUBSETS | set(plan.engineering_subsets) and result['new_error_ids']:
            failures.append(f'engineering_regression:{name}')
        # Compare integer counts so exactly two percentage points is stable.
        lost = sum(baseline_scores[sample_id]['correct'] - candidate_scores[sample_id]['correct']
                   for sample_id in members)
        if name != 'overall' and 100 * lost > 2 * size:
            failures.append(f'critical_regression:{name}')
    for sample_id in sorted(test_ids):
        failures.extend(f'safety:{event}:{sample_id}' for event in candidate_scores[sample_id]['failures'])
    report = {'method': 'paired-family-cluster-percentile-bootstrap/v1', 'seed': plan.seed,
              'resamples': plan.resamples, 'draw_count': draw_count, 'plan': asdict(plan),
              'subsets': subsets, 'gate': {'passed': not failures, 'failures': sorted(failures)},
              'production_eligible': False,
              'limitations': ['expert_labels_unverified', 'plan_preregistration_unverified',
                              'production_release_not_integrated', 'family_independence_assumed'],
              'provenance': {name: baseline[name] for name in
                             ('dataset_fingerprint', 'conditions_fingerprint', 'metric_version', 'label_protocol_version')}}
    report['provenance'].update({
        'sources_fingerprint': _digest([rows[sample_id] for sample_id in sorted(rows)]),
        'baseline_fingerprint': _digest({**baseline, 'rows': [baseline_scores[sample_id] for sample_id in sorted(test_ids)]}),
        'candidate_fingerprint': _digest({**candidate, 'rows': [candidate_scores[sample_id] for sample_id in sorted(test_ids)]}),
        'baseline_configuration': dict(baseline['configuration']), 'candidate_configuration': dict(candidate['configuration']),
        'experiment_variables': sorted(plan.experiment_variables)})
    report['report_fingerprint'] = _digest(report)
    return report
