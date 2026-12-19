from dataclasses import asdict, dataclass
import hashlib
import json
import math
import re


_SHA256 = re.compile(r'^[0-9a-f]{64}$', re.IGNORECASE)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _metric(name, value):
    if type(value) not in (int, float) or not math.isfinite(value):
        return False
    # Accuracy/coverage/leakage are proportions; latency is a duration and
    # therefore may be greater than one while still rejecting negatives.
    return value >= 0 if name.endswith('_ms') else 0 <= value <= 1


@dataclass(frozen=True)
class EvaluationResult:
    name: str
    value: float
    sample_set: str
    model_version: str
    code_revision: str
    metric_version: str
    sample_size: int
    run_fingerprint: str

    def __post_init__(self):
        if (not all(_text(value) for value in (
                self.name, self.sample_set, self.model_version,
                self.code_revision, self.metric_version))
                or not _metric(self.name, self.value)
                or type(self.sample_size) is not int or self.sample_size < 1
                or not isinstance(self.run_fingerprint, str)
                or not _SHA256.fullmatch(self.run_fingerprint)):
            raise ValueError('Invalid evaluation result')

    def fingerprint(self):
        encoded = json.dumps(asdict(self), sort_keys=True, separators=(',', ':')).encode()
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class MetricThreshold:
    name: str
    minimum: float | None = None
    maximum: float | None = None

    def __post_init__(self):
        if (not _text(self.name) or self.minimum is None and self.maximum is None
                or self.minimum is not None and not _metric(self.name, self.minimum)
                or self.maximum is not None and not _metric(self.name, self.maximum)
                or self.minimum is not None and self.maximum is not None
                and self.minimum > self.maximum):
            raise ValueError('Invalid metric threshold')


@dataclass(frozen=True)
class ReleaseGate:
    passed: bool
    failures: tuple[str, ...]


def evaluate_release(results, thresholds, artifacts=()):
    """Evaluate metrics and, when supplied, the local artifact evidence gate."""
    results, thresholds = tuple(results), tuple(thresholds)
    if (not results or not thresholds
            or any(not isinstance(item, EvaluationResult) for item in results)
            or any(not isinstance(item, MetricThreshold) for item in thresholds)):
        raise ValueError('Evaluation results and thresholds are required')
    result_map = {item.name: item for item in results}
    threshold_map = {item.name: item for item in thresholds}
    if len(result_map) != len(results) or len(threshold_map) != len(thresholds):
        raise ValueError('Duplicate evaluation metric')
    if not threshold_map.keys() <= result_map.keys():
        raise ValueError('Required evaluation metric is missing')
    provenance = {
        (item.sample_set, item.model_version, item.code_revision,
         item.metric_version, item.sample_size, item.run_fingerprint)
        for item in results
    }
    if len(provenance) != 1:
        raise ValueError('Evaluation provenance does not match')
    failures = list(
        name for name, threshold in threshold_map.items()
        if ((threshold.minimum is not None and result_map[name].value < threshold.minimum)
            or (threshold.maximum is not None and result_map[name].value > threshold.maximum))
    )
    artifacts = tuple(artifacts)
    if artifacts:
        from .governance import ArtifactRecord, evaluate_artifact
        if any(not isinstance(item, ArtifactRecord) for item in artifacts):
            raise ValueError('Artifact records are required')
        for artifact in artifacts:
            gate = evaluate_artifact(artifact)
            failures.extend(f'artifact:{artifact.name}:{reason}' for reason in gate.failures)
    failures = tuple(failures)
    return ReleaseGate(not failures, failures)
