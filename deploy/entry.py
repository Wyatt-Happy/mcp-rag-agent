"""Start one workload per container using only this installation's private volumes."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

INSTANCE = Path('/instance')
STATE = Path('/runtime/deployment.json')
APP = [sys.executable, 'manage.py']
WORKERS = {'worker': 'celery', 'graph': 'mra-graph', 'collector': 'mra-resource'}


def configure():
    keys = json.loads((INSTANCE / 'keys.json').read_text())
    if keys['id'] != Path('/runtime/.instance').read_text():
        raise RuntimeError('Wrong runtime volume for this instance')
    # Resolve the private Compose services at startup. Django checks the actual IPs.
    broker = socket.gethostbyname('queue')
    vector = socket.gethostbyname('milvus')
    os.environ.update(
        MCP_RAG_SECRET_KEY=keys['django'], MCP_RAG_MFA_ENCRYPTION_KEY=keys['mfa'],
        MCP_RAG_ALLOWED_HOSTS='localhost,127.0.0.1',
        MCP_RAG_DB_NAME='workspace', MCP_RAG_DB_USER='workspace', MCP_RAG_DB_HOST='database',
        MCP_RAG_DB_PASSWORD=keys['db'], PGSSLROOTCERT='/instance/database-ca.crt',
        MCP_RAG_CELERY_BROKER_URL=f"redis://:{keys['redis']}@{broker}:6379/0",
        MCP_RAG_RETRIEVAL_MILVUS_URL=f'http://{vector}:19530',
        MCP_RAG_OBJECT_ROOT='/runtime/objects', MCP_RAG_DISK_LOCK_ROOT='/runtime/locks',
        MCP_RAG_DEPLOYMENT_ID=keys['id'], MCP_RAG_DEPLOYMENT_STATE_FILE=str(STATE),
        MCP_RAG_AUTHORIZATION_ANCHOR_TRUST_FILE='/anchors/trust.json',
        MCP_RAG_CLAMD_SOCKET_PATH='/scanner/clamd.sock',
        DJANGO_SETTINGS_MODULE='config.settings', NO_PROXY='*', no_proxy='*')
    for name in ('objects', 'collector', 'locks'):
        (STATE.parent / name).mkdir(mode=0o700, exist_ok=True)
    return keys['id']


def ready_state():
    try:
        data = json.loads(STATE.read_text())
        if data.get('boot_id') == Path('/proc/sys/kernel/random/boot_id').read_text().strip() and data.get('collector_ready'):
            return data['environment']
    except FileNotFoundError:
        pass
    return None


def web():
    # The first boot serves the setup wizard. Re-read settings once after setup.
    before = ready_state()
    command = [sys.executable, '-m', 'uvicorn', 'server:application', '--host', '0.0.0.0',
               '--port', '8443', '--lifespan', 'off', '--no-proxy-headers', '--no-access-log',
               '--ws', 'none', '--ssl-keyfile', '/https/server.key', '--ssl-certfile', '/https/server.crt']
    if before is not None:
        os.execv(sys.executable, command)
    process = subprocess.Popen(command)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        while process.poll() is None:
            if ready_state() is not None:
                break
            time.sleep(2)
        if process.poll() is not None:
            raise SystemExit(process.returncode)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=45)
    os.execv(sys.executable, command)


def main(role):
    deployment = configure()
    if role == 'web':
        web()
    elif role == 'migrate':
        os.execv(sys.executable, APP + ['migrate', '--noinput'])
    elif role == 'bootstrap':
        os.execv(sys.executable, APP + ['bootstrap_deployment', '--signer-dir', '/signer',
                 '--state-file', str(STATE), '--host-id', 'single-host', '--deployment-id', deployment])
    elif role == 'status':
        from status import report
        report(ready_state() is not None)
    elif role in WORKERS or role == 'scheduler':
        while ready_state() is None:
            time.sleep(3)
        if role == 'scheduler':
            args = ['beat', '--schedule=/runtime/celerybeat-schedule']
        else:
            args = ['worker', '--hostname=' + role + '@%h', '--queues=' + WORKERS[role],
                    '--concurrency=1', '--pool=solo', '--without-gossip', '--without-mingle']
        os.execvp('celery', ['celery', '-A', 'config', *args, '--loglevel=WARNING'])
    else:
        raise SystemExit('Expected web, migrate, bootstrap, worker, graph, collector, scheduler or status')


if __name__ == '__main__':
    main(sys.argv[1])
