from dataclasses import asdict, dataclass
import re


_LSN = re.compile(r'^[0-9A-F]+/[0-9A-F]+$', re.IGNORECASE)
_SHA256 = re.compile(r'^[0-9a-f]{64}$', re.IGNORECASE)
_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$')


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{label} is required')
    return value.strip()


def _key(value):
    value = _text(value, 'Object key')
    if value.startswith(('/', '\\')) or '..' in value.replace('\\', '/').split('/'):
        raise ValueError('Unsafe object key')
    return value


def _lsn_value(value):
    if not isinstance(value, str) or not _LSN.fullmatch(value):
        raise ValueError('Invalid PostgreSQL LSN')
    high, low = value.split('/')
    high_value, low_value = int(high, 16), int(low, 16)
    # PostgreSQL represents an LSN as two unsigned 32-bit hexadecimal words.
    # Accepting a wider low word would make lexical-looking values that cannot
    # be emitted by pg_current_wal_lsn() and break ordering at recovery time.
    if high_value > 0xFFFFFFFF or low_value > 0xFFFFFFFF:
        raise ValueError('Invalid PostgreSQL LSN')
    return (high_value << 32) + low_value


@dataclass(frozen=True)
class ObjectVersion:
    key: str
    version_id: str
    sha256: str

    def __post_init__(self):
        object.__setattr__(self, 'key', _key(self.key))
        object.__setattr__(self, 'version_id', _text(self.version_id, 'Object version'))
        if not isinstance(self.sha256, str) or not _SHA256.fullmatch(self.sha256):
            raise ValueError('Object SHA-256 is required')
        object.__setattr__(self, 'sha256', self.sha256.lower())


@dataclass(frozen=True)
class IndexGeneration:
    name: str
    generation: int

    def __post_init__(self):
        if not isinstance(self.name, str) or not _NAME.fullmatch(self.name):
            raise ValueError('Invalid index name')
        if type(self.generation) is not int or self.generation < 1:
            raise ValueError('Invalid index generation')


@dataclass(frozen=True)
class DeletionMarker:
    key: str
    version_id: str

    def __post_init__(self):
        object.__setattr__(self, 'key', _key(self.key))
        object.__setattr__(self, 'version_id', _text(
            self.version_id, 'Deletion marker version'))


@dataclass(frozen=True)
class RecoveryManifest:
    watermark: int
    database_lsn: str
    object_versions: tuple[ObjectVersion, ...]
    index_generations: tuple[IndexGeneration, ...]
    graph_version: str
    review_version: str
    deletion_markers: tuple[DeletionMarker, ...]
    schema_version: int = 1

    def __post_init__(self):
        if type(self.watermark) is not int or self.watermark < 1:
            raise ValueError('Invalid common watermark')
        _lsn_value(self.database_lsn)
        object.__setattr__(self, 'database_lsn', self.database_lsn.upper())
        object.__setattr__(self, 'graph_version', _text(self.graph_version, 'Graph version'))
        object.__setattr__(self, 'review_version', _text(self.review_version, 'Review version'))
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError('Unsupported recovery manifest schema')
        self._validate_records(self.object_versions, ObjectVersion, 'object versions')
        self._validate_records(self.index_generations, IndexGeneration, 'index generations')
        if type(self.deletion_markers) is not tuple or any(
                not isinstance(item, DeletionMarker) for item in self.deletion_markers):
            raise ValueError('Invalid deletion markers')
        # Object storage and indexes are versioned.  A manifest therefore may
        # legitimately carry several versions for one logical key/name; only
        # the complete immutable identity must be unique.
        object_versions = tuple(sorted(
            self.object_versions, key=lambda item: (item.key, item.version_id)))
        index_generations = tuple(sorted(
            self.index_generations, key=lambda item: (item.name, item.generation)))
        deletion_markers = tuple(sorted(
            self.deletion_markers, key=lambda item: (item.key, item.version_id)))
        object.__setattr__(self, 'object_versions', object_versions)
        object.__setattr__(self, 'index_generations', index_generations)
        object.__setattr__(self, 'deletion_markers', deletion_markers)
        for records, key in (
                (self.object_versions, lambda item: (item.key, item.version_id)),
                (self.index_generations, lambda item: (item.name, item.generation)),
                (self.deletion_markers, lambda item: (item.key, item.version_id))):
            values = [key(item) for item in records]
            if len(values) != len(set(values)):
                raise ValueError('Duplicate recovery record')

    @staticmethod
    def _validate_records(records, kind, label):
        if type(records) is not tuple or any(
                not isinstance(item, kind) for item in records):
            raise ValueError(f'Invalid {label}')

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        expected = {
            'watermark', 'database_lsn', 'object_versions', 'index_generations',
            'graph_version', 'review_version', 'deletion_markers', 'schema_version',
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError('Invalid recovery manifest fields')
        try:
            return cls(
                watermark=value['watermark'], database_lsn=value['database_lsn'],
                object_versions=tuple(ObjectVersion(**item) for item in value['object_versions']),
                index_generations=tuple(IndexGeneration(**item) for item in value['index_generations']),
                graph_version=value['graph_version'], review_version=value['review_version'],
                deletion_markers=tuple(DeletionMarker(**item) for item in value['deletion_markers']),
                schema_version=value['schema_version'],
            )
        except (KeyError, TypeError) as exc:
            raise ValueError('Invalid recovery manifest') from exc

    def covers(self, *, watermark, database_lsn, index_name, index_generation):
        return (
            type(watermark) is int and watermark == self.watermark
            and isinstance(database_lsn, str)
            and database_lsn.upper() == self.database_lsn.upper()
            and IndexGeneration(index_name, index_generation) in self.index_generations
        )


@dataclass(frozen=True)
class ReconciliationResult:
    status: str
    mismatches: tuple[str, ...] = ()


def reconcile_manifests(primary, replica):
    if not isinstance(primary, RecoveryManifest) or not isinstance(replica, RecoveryManifest):
        raise ValueError('Recovery manifests are required')
    primary_objects = {(item.key, item.version_id): item.sha256
                       for item in primary.object_versions}
    replica_objects = {(item.key, item.version_id): item.sha256
                       for item in replica.object_versions}
    integrity_conflicts = tuple(
        key for key in primary_objects.keys() & replica_objects.keys()
        if primary_objects[key].lower() != replica_objects[key].lower()
    )
    if integrity_conflicts:
        return ReconciliationResult('corruption', ('object_versions',))
    fields = (
        'watermark', 'database_lsn', 'object_versions', 'index_generations',
        'graph_version', 'review_version', 'deletion_markers',
    )
    mismatches = tuple(name for name in fields if getattr(primary, name) != getattr(replica, name))
    if (replica.watermark < primary.watermark
            and _lsn_value(replica.database_lsn) <= _lsn_value(primary.database_lsn)):
        return ReconciliationResult('replication_delay', mismatches)
    return ReconciliationResult('corruption', mismatches) if mismatches else ReconciliationResult('matched')


def authorize_promotion(candidate, approved_manifest, *, old_primary_isolated, approved_by):
    if type(old_primary_isolated) is not bool or not old_primary_isolated:
        raise PermissionError('Old primary must be isolated before promotion')
    if (not isinstance(candidate, RecoveryManifest)
            or not isinstance(approved_manifest, RecoveryManifest)
            or not isinstance(approved_by, str) or not approved_by.strip()):
        raise ValueError('Manifest and operator approval are required')
    if candidate != approved_manifest:
        raise ValueError('Candidate does not match the approved recovery point')
    return True
