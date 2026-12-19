from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import random
from threading import Lock
from time import perf_counter


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class BenchmarkRun:
    operation: str
    concurrency: int
    samples: int
    cache_mode: str
    model_version: str
    model_quantization: str
    prompt_version: str
    p95_ms: float
    throughput_per_second: float
    error_rate: float
    dataset_version: str
    code_revision: str
    hardware_profile: str
    network_profile: str
    parser_version: str
    tokenizer_version: str
    chunking_version: str
    embedding_version: str
    reranker_version: str
    index_config_version: str
    dictionary_version: str
    ontology_version: str
    policy_version: int
    context_tokens: int
    output_tokens: int
    filter_ratio: float
    seed: int
    dataset_kind: str = 'synthetic'
    index_backend: str = 'synthetic'
    index_version: str = 'synthetic-v1'
    evidence_level: str = 'synthetic'
    hardware_attestation: str | None = None
    cache_hits: int | None = None
    cache_misses: int | None = None

    def __post_init__(self):
        if self.cache_hits is None and self.cache_misses is None:
            object.__setattr__(self, 'cache_hits', 0)
            object.__setattr__(self, 'cache_misses', self.samples)
        strings = (
            self.operation, self.model_version, self.model_quantization,
            self.prompt_version, self.dataset_version, self.code_revision,
            self.hardware_profile, self.network_profile, self.parser_version,
            self.tokenizer_version, self.chunking_version, self.embedding_version,
            self.reranker_version, self.index_config_version,
            self.dictionary_version, self.ontology_version,
            self.dataset_kind, self.index_backend, self.index_version,
        )
        integers = (
            self.concurrency, self.samples, self.policy_version,
            self.context_tokens, self.output_tokens,
        )
        if (not all(_text(value) for value in strings)
                or not all(type(value) is int and value > 0 for value in integers)
                or self.concurrency > 64 or self.samples > 100_000
                or self.cache_mode not in {'cold', 'warm'}
                or not _number(self.p95_ms) or self.p95_ms < 0
                or not _number(self.throughput_per_second) or self.throughput_per_second < 0
                or not _number(self.error_rate) or not 0 <= self.error_rate <= 1
                or not _number(self.filter_ratio) or not 0 <= self.filter_ratio <= 1
                or type(self.seed) is not int or self.seed < 0
                or self.evidence_level not in {'synthetic', 'real_index', 'hardware'}
                or self.evidence_level == 'synthetic' and self.dataset_kind != 'synthetic'
                or self.evidence_level == 'synthetic'
                and (self.index_backend != 'synthetic'
                     or self.index_version != 'synthetic-v1')
                or self.evidence_level != 'synthetic' and self.dataset_kind == 'synthetic'
                or self.evidence_level != 'synthetic'
                and (self.index_backend == 'synthetic'
                     or self.index_version == 'synthetic-v1')
                or self.evidence_level == 'hardware' and self.dataset_kind != 'approved'
                or self.evidence_level == 'hardware'
                and not _text(self.hardware_attestation)
                or type(self.cache_hits) is not int or self.cache_hits < 0
                or type(self.cache_misses) is not int or self.cache_misses < 0
                or self.cache_hits + self.cache_misses != self.samples):
            raise ValueError('Invalid benchmark metadata')

    def to_dict(self):
        result = asdict(self)
        result['hardware_acceptance'] = self.hardware_acceptance
        return result

    @property
    def hardware_acceptance(self):
        """Only explicitly attested, non-synthetic runs can claim hardware scope."""
        return self.evidence_level == 'hardware' and self.dataset_kind != 'synthetic'

    def fingerprint(self):
        encoded = json.dumps(self.to_dict(), sort_keys=True, separators=(',', ':')).encode()
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class BenchmarkThreshold:
    metric: str
    minimum: float | None = None
    maximum: float | None = None

    def __post_init__(self):
        bounds = (self.minimum, self.maximum)
        if (not _text(self.metric)
                or self.metric not in {'p95_ms', 'throughput_per_second', 'error_rate'}
                or all(value is None for value in bounds)
                or any(value is not None and not _number(value) for value in bounds)
                or any(value is not None and value < 0 for value in bounds)
                or self.metric == 'error_rate'
                and any(value is not None and value > 1 for value in bounds)
                or self.minimum is not None and self.maximum is not None
                and self.minimum > self.maximum):
            raise ValueError('Invalid benchmark threshold')


@dataclass(frozen=True)
class BenchmarkGate:
    passed: bool
    failures: tuple[str, ...]


def evaluate_benchmark(run, thresholds):
    if not isinstance(run, BenchmarkRun):
        raise ValueError('Benchmark run is required')
    thresholds = tuple(thresholds)
    if not thresholds or any(not isinstance(item, BenchmarkThreshold) for item in thresholds):
        raise ValueError('Benchmark thresholds are required')
    names = [item.metric for item in thresholds]
    if len(names) != len(set(names)):
        raise ValueError('Duplicate benchmark threshold')
    failures = tuple(
        item.metric for item in thresholds
        if ((item.minimum is not None and getattr(run, item.metric) < item.minimum)
            or (item.maximum is not None and getattr(run, item.metric) > item.maximum))
    )
    return BenchmarkGate(not failures, failures)


@dataclass(frozen=True)
class BenchmarkConfig:
    """Immutable input metadata for one reproducible benchmark run."""

    operation: str
    concurrency: int
    samples: int
    cache_mode: str
    model_version: str
    model_quantization: str
    prompt_version: str
    dataset_version: str
    code_revision: str
    hardware_profile: str
    network_profile: str
    parser_version: str
    tokenizer_version: str
    chunking_version: str
    embedding_version: str
    reranker_version: str
    index_config_version: str
    dictionary_version: str
    ontology_version: str
    policy_version: int
    context_tokens: int
    output_tokens: int
    filter_ratio: float
    seed: int
    dataset_kind: str = 'synthetic'
    index_backend: str = 'synthetic'
    index_version: str = 'synthetic-v1'
    evidence_level: str = 'synthetic'
    hardware_attestation: str | None = None

    def __post_init__(self):
        # Reuse BenchmarkRun's complete metadata contract without duplicating
        # validation rules. Measurements are filled in by run_benchmark.
        BenchmarkRun(
            **asdict(self), p95_ms=0, throughput_per_second=0,
            error_rate=0, cache_hits=0, cache_misses=self.samples)

    def to_run(self, *, p95_ms, throughput_per_second, error_rate,
               cache_hits, cache_misses):
        return BenchmarkRun(
            **asdict(self), p95_ms=p95_ms,
            throughput_per_second=throughput_per_second,
            error_rate=error_rate, cache_hits=cache_hits,
            cache_misses=cache_misses)


@dataclass(frozen=True)
class SyntheticCase:
    """A deterministic, non-enterprise query used only for contract tests."""

    case_id: str
    query: str


def build_synthetic_cases(samples, seed=0):
    if type(samples) is not int or samples < 1:
        raise ValueError('Synthetic sample count must be a positive integer')
    if type(seed) is not int or seed < 0:
        raise ValueError('Synthetic seed must be a non-negative integer')
    randomizer = random.Random(seed)
    return tuple(
        SyntheticCase(
            case_id=f'synthetic-{index + 1:06d}',
            query=f'synthetic query {randomizer.getrandbits(64):016x}',
        )
        for index in range(samples)
    )


def _synthetic_index(case):
    return {'case_id': case.case_id, 'match': case.query}


def _cache_key(case):
    try:
        hash(case)
    except TypeError:
        return json.dumps(case, sort_keys=True, default=str, separators=(',', ':'))
    return case


def _p95_ms(durations):
    ordered = sorted(durations)
    rank = max(1, math.ceil(len(ordered) * 0.95)) - 1
    return ordered[rank] * 1000


def run_benchmark(config, cases=None, index=None):
    """Run bounded concurrent measurements against synthetic or real index code.

    Synthetic runs use a local deterministic adapter. Any non-synthetic run must
    provide an explicit callable adapter; there is no fallback to synthetic data.
    """
    if not isinstance(config, BenchmarkConfig):
        raise ValueError('Benchmark config is required')
    cases = build_synthetic_cases(config.samples, config.seed) if cases is None else tuple(cases)
    if len(cases) != config.samples:
        raise ValueError('Benchmark case count must equal samples')
    if config.dataset_kind == 'synthetic':
        index = _synthetic_index if index is None else index
    elif not callable(index):
        raise ValueError('A real index adapter is required for non-synthetic benchmarks')
    if not callable(index):
        raise ValueError('Benchmark index adapter is required')

    cache = {}
    cache_lock = Lock()
    if config.cache_mode == 'warm':
        for case in cases:
            key = _cache_key(case)
            if key not in cache:
                # Warm-up is outside the measured window.  A failed warm-up
                # must still be measured as a bounded adapter failure instead
                # of aborting the whole run before an error rate exists.
                try:
                    cache[key] = index(case)
                except Exception:  # noqa: BLE001 - measured below
                    pass

    durations = []
    errors = []
    cache_hits = 0
    cache_misses = 0
    metrics_lock = Lock()

    def measure(case):
        nonlocal cache_hits, cache_misses
        started = perf_counter()
        try:
            key = _cache_key(case)
            cached = False
            if config.cache_mode == 'warm':
                # Keep the lookup and fill in one critical section.  Otherwise
                # two concurrent requests for the same warm key can both miss
                # and invoke a real index adapter, making cache metrics and
                # adapter side effects nondeterministic.
                with cache_lock:
                    cached = key in cache
                    if cached:
                        value, hit = cache[key], True
                    else:
                        value = index(case)
                        cache[key] = value
                        hit = False
            else:
                value = index(case)
                hit = False
            # Force callback side effects to occur before timing is recorded;
            # returned values are intentionally opaque to this latency runner.
            del value
            elapsed = perf_counter() - started
            with metrics_lock:
                durations.append(elapsed)
                if hit:
                    cache_hits += 1
                else:
                    cache_misses += 1
        except Exception as exc:  # noqa: BLE001 - benchmark records failures
            elapsed = perf_counter() - started
            with metrics_lock:
                durations.append(elapsed)
                errors.append(exc)
                cache_misses += 1

    started = perf_counter()
    with ThreadPoolExecutor(max_workers=config.concurrency) as executor:
        list(executor.map(measure, cases))
    wall_seconds = max(perf_counter() - started, 1e-9)
    return config.to_run(
        p95_ms=_p95_ms(durations),
        throughput_per_second=len(cases) / wall_seconds,
        error_rate=len(errors) / len(cases),
        cache_hits=cache_hits,
        cache_misses=cache_misses)
