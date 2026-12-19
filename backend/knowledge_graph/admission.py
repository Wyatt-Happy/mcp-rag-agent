"""Short-lived authorization for one model binding and one worker credential."""
from dataclasses import dataclass

from identity.services import ServiceAccountDenied, authorize_service_account
from model_gateway.models import ModelBinding

from .batch_receipts import source_stamp
from .candidates import current_sources
from .models import GraphExtraction


SCOPE = 'knowledge_graph.extract'


class Invalidated(Exception):
    """A known change in the service, model binding or source invalidated this pass."""


@dataclass(frozen=True, slots=True)
class GraphAccess:
    account_id: int
    credential_revision: int
    purpose: str
    profile_id: int
    binding_revision: int

    @classmethod
    def for_client(cls, client, *, service_account_id, credential_revision):
        # Model profiles are immutable. The binding revision changes even when
        # switching back to the exact same profile. Do not keep keys or endpoints.
        config = client.configuration
        return cls(service_account_id, credential_revision, config['purpose'],
                   config['profile_id'], config['binding_revision'])

    def check(self, *, lock=False):
        try:
            authorize_service_account(self.account_id, credential_revision=self.credential_revision,
                                      scope=SCOPE, lock=lock)
        except ServiceAccountDenied:
            raise Invalidated('service_revoked') from None
        bindings = ModelBinding.objects
        if lock:
            bindings = bindings.select_for_update()
        if not bindings.filter(purpose=self.purpose, profile_id=self.profile_id, revision=self.binding_revision).exists():
            raise Invalidated('model_changed')

    def before_batch(self, record, batch):
        self.check()
        if self.profile_id != record.model_profile_id:
            raise Invalidated('model_changed')
        if not GraphExtraction.objects.filter(pk=record.pk, started_at=record.started_at,
                                               status=GraphExtraction.Status.RUNNING).exists():
            raise Invalidated('claim_lost')
        # This also covers retries and split batches after a foreground pause.
        # Restrict the read to the very chunks about to leave the worker.
        expected = {chunk.pk: source_stamp(chunk) for _, chunk in batch}
        rows = current_sources().filter(pk__in=expected, version_id=record.version_id,
                                        parse_artifact_id=record.parse_artifact_id)
        if expected != {chunk.pk: source_stamp(chunk) for chunk in rows}:
            raise Invalidated('source_changed')
