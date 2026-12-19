"""Verify opaque training packages; hashing never executes or loads weights."""
from django.conf import settings
from documents.verification import ObjectVerificationError, verify_private_object


class ArtifactVerificationError(ValueError):
    pass


def verify_training_artifact(run, reference, expected_sha256):
    prefix = f'training-artifacts/{run.dataset.knowledge_base_id}/{run.pk}/'
    if not isinstance(reference, str) or not reference.startswith(prefix):
        raise ArtifactVerificationError('Training artifact scope is invalid')
    try:
        return verify_private_object(reference, expected_sha256,
                                     max_bytes=settings.MCP_RAG_MAX_TRAINING_ARTIFACT_BYTES)
    except ObjectVerificationError as error:
        raise ArtifactVerificationError(f'Training artifact verification failed: {error.code}') from None
