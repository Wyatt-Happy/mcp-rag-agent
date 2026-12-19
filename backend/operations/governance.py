"""Small, fail-closed T18/T19 governance contracts.

These helpers validate release metadata and replay provenance locally.  They do
not scan dependencies, contact a registry, or claim that a production node is
safe; callers must supply the evidence produced by those systems.
"""

from dataclasses import asdict, dataclass
from datetime import date, datetime
import hashlib
import json
import math
import re


_SHA256 = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_KINDS = {"software", "container", "dependency", "model", "material", "config"}
_SCANNED_KINDS = {"software", "container", "dependency"}


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} is required")
    return value.strip()


def _sha(value, label):
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{label} must be a SHA-256 digest")
    return value.lower()


def _replay_date(value):
    """Accept an ISO calendar date or an explicitly zoned timestamp."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Replay date is required')
    value = value.strip()
    try:
        date.fromisoformat(value)
        return value
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as exc:
        raise ValueError('Replay date must be ISO formatted') from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError('Replay timestamp must include a timezone')
    return value


def sha256_text(value):
    """Return a digest for a value that may not be retained in replay data."""

    return hashlib.sha256(_text(value, "Value").encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ArtifactRecord:
    """Evidence supplied for one publishable artifact.

    ``sbom_sha256`` is required only for executable software/container/dependency
    artifacts.  Model weights keep a separate source/license record; their
    inference dependencies are represented by their own software records.
    """

    kind: str
    name: str
    version: str
    sha256: str
    source: str
    license: str
    sbom_sha256: str | None = None
    scan_status: str = "not_applicable"
    scan_age_days: int | None = None
    blocking_vulnerability: bool = False

    def __post_init__(self):
        if self.kind not in _KINDS:
            raise ValueError("Unsupported artifact kind")
        for value, label in ((self.name, "Artifact name"),
                              (self.version, "Artifact version"),
                              (self.source, "Artifact source"),
                              (self.license, "Artifact license")):
            _text(value, label)
        object.__setattr__(self, "name", self.name.strip())
        object.__setattr__(self, "version", self.version.strip())
        object.__setattr__(self, "source", self.source.strip())
        object.__setattr__(self, "license", self.license.strip())
        object.__setattr__(self, "sha256", _sha(self.sha256, "Artifact"))
        if self.sbom_sha256 is not None:
            object.__setattr__(self, "sbom_sha256", _sha(self.sbom_sha256, "SBOM"))
        if self.scan_status not in {"passed", "failed", "expired", "unavailable", "not_applicable"}:
            raise ValueError("Invalid artifact scan status")
        if self.scan_age_days is not None and (
                type(self.scan_age_days) is not int or self.scan_age_days < 0):
            raise ValueError("Invalid artifact scan age")
        if type(self.blocking_vulnerability) is not bool:
            raise ValueError("Invalid vulnerability status")

    def fingerprint(self):
        encoded = json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class ArtifactGate:
    passed: bool
    failures: tuple[str, ...] = ()


def evaluate_artifact(record, *, max_scan_age_days=7):
    """Fail closed when required release evidence is missing or stale."""

    if not isinstance(record, ArtifactRecord):
        raise ValueError("Artifact record is required")
    if type(max_scan_age_days) is not int or not 1 <= max_scan_age_days <= 30:
        raise ValueError("Invalid scan age limit")
    failures = []
    if record.kind in _SCANNED_KINDS:
        if record.sbom_sha256 is None:
            failures.append("sbom_missing")
        if record.scan_status != "passed":
            failures.append("scan_not_passed")
        if record.scan_age_days is None or record.scan_age_days > max_scan_age_days:
            failures.append("scan_stale")
    elif record.scan_status not in {"not_applicable", "passed"}:
        failures.append("unexpected_scan_status")
    if record.blocking_vulnerability:
        failures.append("blocking_vulnerability")
    return ArtifactGate(not failures, tuple(failures))


@dataclass(frozen=True)
class ReplayCandidate:
    candidate_id: str
    rank: int
    score: float

    def __post_init__(self):
        _text(self.candidate_id, "Candidate id")
        if type(self.rank) is not int or self.rank < 1:
            raise ValueError("Invalid candidate rank")
        if type(self.score) not in (int, float) or not math.isfinite(self.score):
            raise ValueError("Invalid candidate score")


@dataclass(frozen=True)
class ReplayCitation:
    candidate_id: str
    locator_fingerprint: str

    def __post_init__(self):
        _text(self.candidate_id, "Citation candidate id")
        object.__setattr__(self, "locator_fingerprint",
                           _sha(self.locator_fingerprint, "Citation locator"))


@dataclass(frozen=True)
class ReplayMetadata:
    """Redacted run manifest sufficient to explain replay differences."""

    scope_fingerprint: str
    policy_version: int
    query_fingerprint: str
    temporal_mode: str
    as_of: str | None
    model_revision: str
    model_quantization: str
    inference_backend: str
    tokenizer_version: str
    sampling_fingerprint: str
    prompt_version: str
    prompt_fingerprint: str
    index_version: str
    embedding_version: str
    reranker_version: str
    candidates: tuple[ReplayCandidate, ...]
    citations: tuple[ReplayCitation, ...]
    tool_trace: tuple[str, ...]
    output_fingerprint: str | None
    status: str
    text_configuration: dict | None = None

    def __post_init__(self):
        for value, label in (
                (self.scope_fingerprint, "Scope"),
                (self.query_fingerprint, "Query"),
                (self.sampling_fingerprint, "Sampling"),
                (self.prompt_fingerprint, "Prompt")):
            _sha(value, label)
        for value, label in ((self.model_revision, "Model revision"),
                             (self.model_quantization, "Model quantization"),
                             (self.inference_backend, "Inference backend"),
                             (self.tokenizer_version, "Tokenizer version"),
                             (self.prompt_version, "Prompt version"),
                             (self.index_version, "Index version"),
                             (self.embedding_version, "Embedding version"),
                             (self.reranker_version, "Reranker version")):
            _text(value, label)
        if type(self.policy_version) is not int or self.policy_version < 1:
            raise ValueError("Invalid policy version")
        if self.temporal_mode not in {"current", "historical"}:
            raise ValueError("Invalid temporal mode")
        if self.temporal_mode == "historical":
            object.__setattr__(self, 'as_of', _replay_date(self.as_of))
        if self.as_of is not None:
            object.__setattr__(self, 'as_of', _replay_date(self.as_of))
        if type(self.candidates) is not tuple or any(
                not isinstance(item, ReplayCandidate) for item in self.candidates):
            raise ValueError("Invalid replay candidates")
        ids = [item.candidate_id for item in self.candidates]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate replay candidate")
        if type(self.citations) is not tuple or any(
                not isinstance(item, ReplayCitation) for item in self.citations):
            raise ValueError("Invalid replay citations")
        if any(item.candidate_id not in ids for item in self.citations):
            raise ValueError("Citation is not a replay candidate")
        if type(self.tool_trace) is not tuple or any(
                not isinstance(item, str) or not item.strip() for item in self.tool_trace):
            raise ValueError("Invalid tool trace")
        if self.output_fingerprint is not None:
            _sha(self.output_fingerprint, "Output")
        if self.status not in {"completed", "failed", "cancelled", "unreplayable"}:
            raise ValueError("Invalid replay status")
        configuration = self.text_configuration
        if configuration is not None:
            if (type(configuration) is not dict
                    or set(configuration) != {'schema_version', 'project', 'skill'}
                    or type(configuration['schema_version']) is not int
                    or configuration['schema_version'] != 1):
                raise ValueError('Invalid replay text configuration')
            for source, revision in (('project', 'revision'), ('skill', 'version')):
                record = configuration[source]
                if record is None:
                    continue
                if (type(record) is not dict or set(record) != {'id', revision, 'sha256'}
                        or any(type(record[key]) is not int or not 0 < record[key] < 2**63
                               for key in ('id', revision))
                        or record['sha256'] != _sha(record['sha256'], 'Text configuration')):
                    raise ValueError('Invalid replay text configuration')

    def to_dict(self):
        result = asdict(self)
        if self.text_configuration is None:
            result.pop('text_configuration')
        return result

    def fingerprint(self):
        encoded = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()


def diff_replays(left, right):
    """Return changed manifest fields without exposing redacted content."""

    if not isinstance(left, ReplayMetadata) or not isinstance(right, ReplayMetadata):
        raise ValueError("Replay metadata is required")
    fields = tuple(asdict(left))
    return tuple(name for name in fields if getattr(left, name) != getattr(right, name))
