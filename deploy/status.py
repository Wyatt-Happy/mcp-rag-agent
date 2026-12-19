"""Read-only local health checks. No model inference, file uploads or secrets in output."""
import socket
import urllib.request


def report(ready):
    import django
    import redis
    django.setup()
    from django.conf import settings
    from django.db import connection
    from identity.web_installation import installation_status
    from knowledge_bases.models import InstallationWorkspace
    from model_gateway.models import ModelBinding
    from retrieval.web_search import web_search_configured, web_search_enabled

    with connection.cursor() as cursor:
        cursor.execute('SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()')
        if cursor.fetchone() != (True,):
            raise RuntimeError('Expected PostgreSQL TLS')
    print('PostgreSQL TLS OK')
    if not redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=3).ping():
        raise RuntimeError('Redis unavailable')
    print('Redis OK')
    with urllib.request.urlopen('http://milvus:9091/healthz', timeout=5) as response:
        if response.status != 200:
            raise RuntimeError('Milvus unavailable')
    print('Milvus OK')
    print('Knowledge graph', 'enabled' if settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED else 'disabled')
    print('Installation', installation_status())
    print('Bootstrap', 'ready' if ready else 'waiting for installation or service identities')
    library = InstallationWorkspace.objects.filter(pk=1).values_list('knowledge_base_id', flat=True).first()
    if library is not None:
        print('Workspace library ID', library)
        print('MinerU library scope', 'allowed' if library in settings.MCP_RAG_MINERU_ALLOWED_KB_IDS else 'disabled')
    print('Web search', 'not configured' if not web_search_configured()
          else 'enabled' if web_search_enabled() else 'disabled')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as scanner:
        scanner.settimeout(3)
        try:
            scanner.connect(settings.MCP_RAG_CLAMD_SOCKET_PATH)
            scanner.sendall(b'zPING\0')
            ok = scanner.recv(8).startswith(b'PONG')
        except OSError:
            ok = False
    print('ClamAV', 'OK' if ok else 'not ready, uploads may be blocked')
    print('Bound models', ', '.join(ModelBinding.objects.exclude(profile_id=None)
          .values_list('purpose', flat=True)) or 'none, configure your own models')
    if ready:
        from config.celery import app
        queues = app.control.inspect(timeout=3).active_queues() or {}
        print('Active queues', ', '.join(sorted(row['name'] for group in queues.values() for row in group))
              or 'waiting for workers')
    for host in ('chat', 'embedding', 'rerank'):
        try:
            socket.gethostbyname(host)
        except OSError:
            continue
        address = f'http://{host}:8080'
        try:
            with urllib.request.urlopen(address + '/health', timeout=3) as response:
                healthy = response.status == 200
        except OSError:
            healthy = False
        print(host, address, 'OK' if healthy else 'waiting for model server')
