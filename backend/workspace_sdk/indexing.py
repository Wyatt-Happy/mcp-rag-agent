"""Management-only adapter to the existing workspace's full Milvus rebuild transaction."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from agent_runtime.indexing import (
    ChunkProof,
    EmbeddingSpec,
    IndexConflict,
    IndexSnapshot,
    RebuildPlan,
    rebuild,
)
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Now
from knowledge_bases.models import KnowledgeBase
from retrieval.embedding_pipeline import (
    EmbeddingPipelineError,
    index_embedding_configuration,
    validate_generation_configuration,
)
from retrieval.index_management import _library, rebuild_index
from retrieval.models import IndexGeneration
from retrieval.services import _index_source_chunks, _publication_fingerprints


@dataclass(frozen=True, slots=True)
class WorkspaceIndex:
    """One management operation, one current manager and one library."""

    actor: Any
    library_id: int
    target_dimension: int

    def _manager(self, *, lock: bool = False) -> Any:
        users = get_user_model().objects
        if lock:
            users = users.select_for_update()
        user = users.filter(pk=self.actor.pk, is_active=True).first()
        if user is None or settings.MCP_RAG_RECOVERY_LOCK:
            raise PermissionError("Index unavailable")
        return user

    def inspect(self) -> RebuildPlan:
        user = self._manager()
        kb = _library(user, self.library_id)
        if not kb.published or kb.recovery_authorization_pending or kb.recovery_content_pending:
            raise PermissionError("Index unavailable")
        configuration, fingerprint = index_embedding_configuration(for_write=True)
        if not configuration:
            raise IndexConflict("No target embedding model")
        target = EmbeddingSpec(fingerprint, self.target_dimension)
        cohort = list(IndexGeneration.objects.filter(
            knowledge_base=kb, status=IndexGeneration.Status.ACTIVE).order_by("pk")[:2])
        if len(cohort) > 1 or cohort and (
            not cohort[0].write_active or cohort[0].index_backend != IndexGeneration.Backend.MILVUS
        ):
            raise IndexConflict("A dedicated history migration is required")
        active = None
        if cohort:
            generation = cohort[0]
            try:
                validate_generation_configuration(generation)
                binding_current = True
            except EmbeddingPipelineError:
                binding_current = False
            entries = generation.entries.values_list("chunk_id", "context_metadata").iterator(chunk_size=256)
            try:
                proof = ChunkProof.from_rows((str(key), metadata["source_fingerprint"]) for key, metadata in entries)
            except (KeyError, ValueError, TypeError):
                raise IndexConflict("Unverified active index membership") from None
            if proof.count != generation.chunk_count:
                raise IndexConflict("Inconsistent active index membership")
            active = IndexSnapshot(generation.generation, EmbeddingSpec(
                generation.embedding_version, generation.embedding_dimension), proof, binding_current)
        # rebuild_index is the ordinary full-library operation. Never use it to
        # silently absorb a cohort with tombstones, holds or temporarily hidden sources.
        chunks = _index_source_chunks(kb.pk)
        if chunks.filter(Q(version__document__globally_blocked=True)
                         | Q(version__document__workspace_deleted_at__isnull=False)
                         | Q(version__retention_until__lte=Now())).exists():
            raise IndexConflict("A protected source migration is required")
        rows = ((str(chunk.pk), chunk) for chunk in chunks.iterator(chunk_size=256))
        source = ChunkProof.from_rows(_publication_fingerprints(rows))
        _library(self._manager(), self.library_id)
        return RebuildPlan("workspace", str(kb.pk), str(user.pk), kb.policy_version, target, source, active)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        # Match the product lock order. Keep all SQL pointer changes provisional
        # until the SDK has independently compared the resulting snapshot.
        with transaction.atomic():
            user = self._manager(lock=True)
            _library(user, self.library_id)
            KnowledgeBase.objects.select_for_update().get(pk=self.library_id)
            yield

    def rebuild(self, plan: RebuildPlan) -> IndexSnapshot:
        def publish() -> bool:
            expected = plan.active.generation if plan.active is not None else 0
            success, _status = rebuild_index(self._manager(), self.library_id, expected)
            return success is True

        return rebuild(plan, transaction=self._locked, inspect=self.inspect, publish=publish)
