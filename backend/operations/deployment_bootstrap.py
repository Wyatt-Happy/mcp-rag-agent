"""Finish a deployment automatically after the first web install.

Runs in the separate `bootstrap` service (own UID and signer volume; the app
roles never mount the signing key). Once the single admin exists it:
1. creates the anchor signing key and pin, exports and signs the baseline;
2. issues the machine identities (classify, parse, graph, resource collector);
3. binds the resource collector to this boot of this host;
4. provisions an optional parser policy only for an explicitly configured library;
5. writes the derived settings to the runtime state file the app roles read
   (see MCP_RAG_DEPLOYMENT_STATE_FILE in settings), then keeps anchors fresh.
Every step is idempotent; a host reboot (new boot id) re-binds the collector
under a new generation.
"""
import hashlib
import io
import json
import os
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.utils import timezone

MEMORY_BASIS = 'linux-effective-available-v1'
ACTIONS = ('upload', 'upload_write', 'parse', 'rebuild_create', 'rebuild', 'screening', 'publish', 'generate')
REFRESH_SECONDS = 120


def pressure_config(host_id, generation, collector_sha256=None):
    host = {'generation': generation, 'disks': ['runtime'], 'memory_basis': MEMORY_BASIS}
    if collector_sha256:
        host['collector_sha256'] = collector_sha256
    # A busy worker can delay one 10 s sample; 45 s keeps that from reading as a restart.
    return {'hosts': {host_id: host}, 'actions': {action: [host_id] for action in ACTIONS},
            'freshness_seconds': 60, 'max_gap_seconds': 45,
            'health_limits': {'queued_tasks': {'source': 'database-ingestion-work-v1', 'maximum': 1000}}}


def collector_definition(*, host_id, generation, machine_id, boot_id, device, service_account_id):
    definition = {'host_id': host_id, 'generation': generation, 'machine_id': machine_id, 'boot_id': boot_id,
                  'disks': {'runtime': {'path': '/runtime', 'device': device}},
                  'service_account_id': service_account_id, 'credential_revision': 1,
                  'state_root': '/runtime/collector'}
    encoded = json.dumps(definition, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return encoded, hashlib.sha256(encoded.encode()).hexdigest()


def read_state(path):
    try:
        state = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {'environment': {}}
    return state if isinstance(state, dict) and isinstance(state.get('environment'), dict) else {'environment': {}}


def write_state(path, state):
    target = Path(path)
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(state, sort_keys=True, indent=1))
    os.chmod(temporary, 0o644)
    os.replace(temporary, target)  # readers never see a half-written file


def _facts():
    from identity.models import AdministratorBinding, IdentityState, ManagedLocalIdentity
    from knowledge_bases.installation_scope import installation_workspace
    from operations.workspace_installation import installation_database_fingerprint
    receipt = installation_workspace()
    binding = AdministratorBinding.objects.get(pk=1)
    managed = ManagedLocalIdentity.objects.get(user_id=binding.user_id)
    return {'receipt': receipt, 'user_id': binding.user_id, 'binding_revision': binding.revision,
            'identity_revision': IdentityState.objects.get(user_id=binding.user_id).revision,
            'managed_revision': managed.revision, 'admin_expires_at': managed.expires_at,
            'fingerprint': installation_database_fingerprint()}


def ensure_anchors(signer_dir, deployment_id, facts):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    signer = Path(signer_dir)
    state = signer / 'state'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state.is_symlink():
        raise ValueError('Signer state must be a private directory')
    state.chmod(0o700)
    private, public, config = signer / 'private.pem', signer / 'public.pem', signer / 'config.json'
    if not private.exists():
        key = Ed25519PrivateKey.generate()
        private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        os.chmod(private, 0o600)
        public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                         serialization.PublicFormat.SubjectPublicKeyInfo))
    receipt = facts['receipt']
    if not config.exists():
        # The pin is written once, at the first install, by this deployment service.
        config.write_text(json.dumps({
            'format_version': 1, 'deployment_id': deployment_id,
            'dataset_id': f'{deployment_id}-{receipt.initialization_id}', 'chain_generation': 'initial-v1',
            'key_id': f'{deployment_id}-ed25519-1', 'administrator_id': facts['user_id'],
            'initialization_id': str(receipt.initialization_id), 'manifest_sha256': receipt.manifest_sha256,
            'organization_id': receipt.organization_id, 'project_id': receipt.project_id,
            'knowledge_base_id': receipt.knowledge_base_id, 'public_key_file': str(public),
            'private_key_file': str(private), 'state_directory': str(signer / 'state'),
            'publication_directory': str(Path(settings.MCP_RAG_AUTHORIZATION_ANCHOR_TRUST_FILE).parent)}, indent=1))
        os.chmod(config, 0o600)
    if not Path(settings.MCP_RAG_AUTHORIZATION_ANCHOR_TRUST_FILE).exists():
        # Retry with a fresh export if the first run stopped before publication.
        with tempfile.TemporaryDirectory(dir=signer, prefix='install-') as temp:
            candidate = Path(temp) / 'candidate.json'
            call_command('export_installation_anchors', configuration_file=str(config), output_file=str(candidate))
            call_command('sign_installation_anchors', configuration_file=str(config), candidate_file=str(candidate),
                         candidate_sha256=hashlib.sha256(candidate.read_bytes()).hexdigest())
    else:
        call_command('refresh_installation_anchors', configuration_file=str(config), stdout=io.StringIO())


def _issue(facts, *extra):
    out = io.StringIO()
    expires = min(facts['admin_expires_at'], timezone.now() + timedelta(days=89))
    call_command('issue_workspace_services', '--apply', *extra, target_database_sha256=facts['fingerprint'],
                 user_id=facts['user_id'], identity_revision=facts['identity_revision'],
                 managed_revision=facts['managed_revision'], binding_revision=facts['binding_revision'],
                 initialization_id=str(facts['receipt'].initialization_id), expires_at=expires.isoformat(), stdout=out)
    issued = [json.loads(line) for line in out.getvalue().splitlines() if '"issued"' in line]
    return issued[-1]['services']


def ensure_services(state, facts):
    env = state['environment']
    if 'MCP_RAG_PARSE_SERVICE_ACCOUNT_ID' not in env:
        classify, parse = _issue(facts)
        env.update({'MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID': str(classify['id']),
                    'MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION': str(classify['credential_revision']),
                    'MCP_RAG_PARSE_SERVICE_ACCOUNT_ID': str(parse['id']),
                    'MCP_RAG_PARSE_SERVICE_CREDENTIAL_REVISION': str(parse['credential_revision'])})
    if settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED and 'MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID' not in env:
        (graph,) = _issue(facts, '--graph-extraction')
        env.update({'MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID': str(graph['id']),
                    'MCP_RAG_GRAPH_EXTRACT_SERVICE_CREDENTIAL_REVISION': str(graph['credential_revision']),
                    'MCP_RAG_GRAPH_NIGHTLY_ENABLED': '1'})


def ensure_mineru_policy(facts):
    from ingestion.mineru_client import public_mineru_url
    from reviews.models import EgressPolicy
    if facts['receipt'].knowledge_base_id not in settings.MCP_RAG_MINERU_ALLOWED_KB_IDS:
        return
    local = bool(settings.MCP_RAG_MINERU_LOCAL_API_URL)
    if not local:
        try:
            public_mineru_url()
        except ValueError:
            return
    credential = 'MCP_RAG_MINERU_LOCAL_API_KEY_FILE' if local else 'MCP_RAG_MINERU_API_KEY_FILE'
    if not os.environ.get(credential):
        return
    EgressPolicy.objects.get_or_create(provider='mineru', defaults=dict(
        enabled=True, allowed_purposes=['pdf_parse'], allowed_fields=['pdf_binary'], max_security_level=0,
        credential_ref=credential, retention_policy=('self-hosted task retention' if local else
            'provider default; no persistent copy requested'),
        requires_redaction=False, approved_by_id=facts['user_id'], approved_at=timezone.now()))


def bootstrap_once(*, signer_dir, state_file, host_id, deployment_id):
    """One pass; returns 'waiting', 'reload' (settings must be re-read) or 'ready'."""
    from identity.web_installation import installation_status
    if installation_status() != 'initialized':
        return 'waiting'
    facts = _facts()
    ensure_anchors(signer_dir, deployment_id, facts)
    state = read_state(state_file)
    env = state['environment']
    ensure_services(state, facts)
    boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    generation = 'boot-' + boot_id[:8]
    if state.get('boot_id') != boot_id:
        # A new boot: publish the generation first, then re-read settings so the
        # collector identity is issued against it.
        state.update(boot_id=boot_id, collector_ready=False)
        env['MCP_RAG_RESOURCE_PRESSURE_CONFIG'] = json.dumps(pressure_config(host_id, generation), sort_keys=True)
        env.pop('MCP_RAG_RESOURCE_PRESSURE_COLLECTOR', None)
        write_state(state_file, state)
        return 'reload'
    if not state.get('collector_ready'):
        (pressure,) = _issue(facts, '--resource-pressure-host-id', host_id, '--resource-pressure-generation', generation)
        encoded, digest = collector_definition(
            host_id=host_id, generation=generation, machine_id=Path('/etc/machine-id').read_text().strip(),
            boot_id=boot_id, device=os.stat('/runtime').st_dev, service_account_id=pressure['id'])
        env['MCP_RAG_RESOURCE_PRESSURE_CONFIG'] = json.dumps(pressure_config(host_id, generation, digest), sort_keys=True)
        env['MCP_RAG_RESOURCE_PRESSURE_COLLECTOR'] = encoded
        state['collector_ready'] = True
    ensure_mineru_policy(facts)
    state['ready_at'] = state.get('ready_at') or timezone.now().isoformat()
    write_state(state_file, state)
    return 'ready'


def run_forever(**options):
    while True:
        result = bootstrap_once(**options)
        if result == 'reload':
            # settings only fill keys missing from the environment, so drop the
            # ones this file supplied before re-reading it in a fresh process.
            for key in read_state(options['state_file'])['environment']:
                os.environ.pop(key, None)
            os.execv(sys.executable, [sys.executable, *sys.argv])
        time.sleep(5 if result == 'waiting' else REFRESH_SECONDS)
