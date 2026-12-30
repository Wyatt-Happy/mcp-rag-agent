"""默认要求生产凭证；本地开发必须显式选择local模式。"""
import re
import os
import json
import ssl
from pathlib import Path
from django.core.exceptions import ImproperlyConfigured
from urllib.parse import urlparse
from model_gateway.gateway import _private_endpoint_host

BASE_DIR = Path(__file__).resolve().parent.parent
LOCAL_MODE = os.environ.get('MCP_RAG_MODE') == 'local'
if LOCAL_MODE:
    LOCAL_DIR = Path(os.environ.get('MCP_RAG_LOCAL_DIR') or BASE_DIR / '.runtime').resolve()
    LOCAL_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
# Settings the deployment bootstrap derives after the first web install
# (machine identities, resource collector binding). A real environment value wins.
MCP_RAG_DEPLOYMENT_STATE_FILE = os.environ.get('MCP_RAG_DEPLOYMENT_STATE_FILE', '')
if MCP_RAG_DEPLOYMENT_STATE_FILE:
    try:
        _deployment_environment = json.loads(Path(MCP_RAG_DEPLOYMENT_STATE_FILE).read_text())['environment']
    except (OSError, ValueError, KeyError, TypeError):
        _deployment_environment = {}
    for _key, _value in (_deployment_environment.items() if isinstance(_deployment_environment, dict) else ()):
        if isinstance(_key, str) and _key.startswith('MCP_RAG_') and isinstance(_value, str):
            os.environ.setdefault(_key, _value)
# Both profiles use the workspace planner. Extended tools are opt-in.
MCP_RAG_DIALOGUE_AGENT_ENABLED = os.environ.get('MCP_RAG_DIALOGUE_AGENT_ENABLED') == '1'
# Installation is confined to an isolated read-only pilot database. This
# switches trusted bindings, never ALTER TABLE or per-request RLS state.
MCP_RAG_DOCUMENT_RLS_ENABLED = os.environ.get('MCP_RAG_DOCUMENT_RLS_ENABLED') == '1'
try:
    MCP_RAG_QA_RECONNECT_GRACE_SECONDS = int(os.environ.get(
        'MCP_RAG_QA_RECONNECT_GRACE_SECONDS', '0' if LOCAL_MODE else '30'))
    if not 0 <= MCP_RAG_QA_RECONNECT_GRACE_SECONDS <= 60:
        raise ValueError
except ValueError as exc:
    raise ImproperlyConfigured('MCP_RAG_QA_RECONNECT_GRACE_SECONDS must be 0..60') from exc
MCP_RAG_WORKSPACE_GROUPS_ENABLED = os.environ.get('MCP_RAG_WORKSPACE_GROUPS_ENABLED', '1') == '1'
MCP_RAG_CONVERSATION_ASSET_GUARDS_ENABLED = (
    not LOCAL_MODE or os.environ.get('MCP_RAG_CONVERSATION_ASSET_GUARDS_ENABLED') == '1')
MCP_RAG_RECOVERY_LOCK = os.environ.get('MCP_RAG_RECOVERY_LOCK', '0') not in {'0', 'false', 'False', ''}
MCP_RAG_RECOVERY_SIGNING_KEY = os.environ.get('MCP_RAG_RECOVERY_SIGNING_KEY', '')
MCP_RAG_AUTHORIZATION_ANCHOR_GATE = not LOCAL_MODE or os.environ.get('MCP_RAG_AUTHORIZATION_ANCHOR_GATE') == '1'
MCP_RAG_AUTHORIZATION_ANCHOR_TRUST_FILE = os.environ.get('MCP_RAG_AUTHORIZATION_ANCHOR_TRUST_FILE', '')
MCP_RAG_AUTHORIZATION_ANCHOR_MAX_AGE = 900
MCP_RAG_RESOURCE_PRESSURE_ENABLED = not LOCAL_MODE or os.environ.get('MCP_RAG_RESOURCE_PRESSURE_ENABLED') == '1'
try:
    MCP_RAG_SCOPE_PROVISIONING = json.loads(os.environ.get('MCP_RAG_SCOPE_PROVISIONING', '{}'))
except ValueError:
    MCP_RAG_SCOPE_PROVISIONING = {}
try:
    MCP_RAG_RESOURCE_PRESSURE_CONFIG = json.loads(os.environ.get('MCP_RAG_RESOURCE_PRESSURE_CONFIG', '{}'))
except ValueError:
    # Invalid capacity configuration closes new resource admissions, not login,
    # authorization tightening, cancellation, or the deployment control plane.
    MCP_RAG_RESOURCE_PRESSURE_CONFIG = {}
try:
    pressure_collector_raw = os.environ.get('MCP_RAG_RESOURCE_PRESSURE_COLLECTOR', '{}')
    if len(pressure_collector_raw) > 32768:
        raise ValueError
    MCP_RAG_RESOURCE_PRESSURE_COLLECTOR = json.loads(pressure_collector_raw)
    if not isinstance(MCP_RAG_RESOURCE_PRESSURE_COLLECTOR, dict):
        raise ValueError
except (ValueError, TypeError, RecursionError):
    MCP_RAG_RESOURCE_PRESSURE_COLLECTOR = {}


def positive_setting(name, default):
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError) as error:
        raise ImproperlyConfigured(f'{name} must be a positive integer') from error
    if value < 1:
        raise ImproperlyConfigured(f'{name} must be a positive integer')
    return value


# This selects the one existing bootstrap candidate, never the live admin role.
MCP_RAG_ADMIN_BOOTSTRAP_USER_ID = (
    positive_setting('MCP_RAG_ADMIN_BOOTSTRAP_USER_ID', '')
    if os.environ.get('MCP_RAG_ADMIN_BOOTSTRAP_USER_ID') else None)
SECRET_KEY = os.environ.get('MCP_RAG_SECRET_KEY', '')
MCP_RAG_MFA_ENCRYPTION_KEY = os.environ.get('MCP_RAG_MFA_ENCRYPTION_KEY', '')
if LOCAL_MODE and (not SECRET_KEY or not MCP_RAG_MFA_ENCRYPTION_KEY):
    from .local_keys import instance_keys
    _keys = instance_keys(LOCAL_DIR)
    SECRET_KEY = SECRET_KEY or _keys['django']
    MCP_RAG_MFA_ENCRYPTION_KEY = MCP_RAG_MFA_ENCRYPTION_KEY or _keys['mfa']
if not SECRET_KEY:
    raise ImproperlyConfigured('MCP_RAG_SECRET_KEY is required')
if not LOCAL_MODE and (len(SECRET_KEY) < 50 or len(set(SECRET_KEY)) < 5
                       or SECRET_KEY.startswith(('local-only-', 'django-insecure-'))):
    raise ImproperlyConfigured('A strong deployment secret is required')
DEBUG = False
ALLOWED_HOSTS = ['127.0.0.1', 'localhost'] if LOCAL_MODE else os.environ.get('MCP_RAG_ALLOWED_HOSTS', '').split(',')
if not LOCAL_MODE and (not all(ALLOWED_HOSTS) or '*' in ALLOWED_HOSTS):
    raise ImproperlyConfigured('Explicit MCP_RAG_ALLOWED_HOSTS is required')
if os.environ.get('MCP_RAG_KNOWLEDGE_GRAPH_ENABLED', '1') not in {'0', '1'}:
    raise ImproperlyConfigured('MCP_RAG_KNOWLEDGE_GRAPH_ENABLED must be 0 or 1')
MCP_RAG_KNOWLEDGE_GRAPH_ENABLED = os.environ.get('MCP_RAG_KNOWLEDGE_GRAPH_ENABLED', '1') == '1'
MCP_RAG_KNOWLEDGE_GRAPH_PATHS = MCP_RAG_KNOWLEDGE_GRAPH_ENABLED and os.environ.get('MCP_RAG_KNOWLEDGE_GRAPH_PATHS') == '1'
INSTALLED_APPS = [
    'django.contrib.auth', 'django.contrib.contenttypes', 'django.contrib.sessions', 'rest_framework',
    'identity', 'knowledge_bases', 'documents', 'ingestion', 'retrieval', 'model_gateway', 'conversation',
    'knowledge_graph' if MCP_RAG_KNOWLEDGE_GRAPH_ENABLED else 'config.optional_modules.MinimalBackendConfig',
    'operations', 'reviews', 'agents',
]
MIDDLEWARE = ['operations.recovery_gate.RecoveryGateMiddleware', 'django.middleware.security.SecurityMiddleware', 'django.contrib.sessions.middleware.SessionMiddleware', 'django.middleware.common.CommonMiddleware', 'django.middleware.csrf.CsrfViewMiddleware', 'django.contrib.auth.middleware.AuthenticationMiddleware', 'identity.sessions.IdentitySessionMiddleware', 'django.middleware.clickjacking.XFrameOptionsMiddleware']
ROOT_URLCONF = 'config.urls'
CSRF_FAILURE_VIEW = 'identity.password_views.csrf_failure'
ASGI_APPLICATION = 'config.asgi.application'
if LOCAL_MODE:
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': LOCAL_DIR / 'local.sqlite3'}}
else:
    DATABASES = {'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get('MCP_RAG_DB_NAME', ''),
        'USER': os.environ.get('MCP_RAG_DB_USER', ''),
        'PASSWORD': os.environ.get('MCP_RAG_DB_PASSWORD', ''),
        'HOST': os.environ.get('MCP_RAG_DB_HOST', ''),
        'PORT': os.environ.get('MCP_RAG_DB_PORT', '5432'),
        'OPTIONS': {'sslmode': 'verify-full'},
    }}
    if not all(DATABASES['default'][key] for key in ('NAME', 'USER', 'HOST')):
        raise ImproperlyConfigured('Set MCP_RAG_DB_NAME, MCP_RAG_DB_USER and MCP_RAG_DB_HOST for this installation')
REST_FRAMEWORK = {'DEFAULT_AUTHENTICATION_CLASSES': ['rest_framework.authentication.SessionAuthentication'], 'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated'], 'DEFAULT_RENDERER_CLASSES': ['rest_framework.renderers.JSONRenderer']}
SESSION_COOKIE_SECURE = not LOCAL_MODE
CSRF_COOKIE_SECURE = not LOCAL_MODE
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
SECURE_SSL_REDIRECT = not LOCAL_MODE
SECURE_HSTS_SECONDS = 31536000 if not LOCAL_MODE else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not LOCAL_MODE
SECURE_HSTS_PRELOAD = not LOCAL_MODE
SECURE_CONTENT_TYPE_NOSNIFF = True
from .https_entry import https_entry_configuration

_web_https_entry = https_entry_configuration(os.environ)
MCP_RAG_WEB_HTTPS_ORIGIN = _web_https_entry[0] if _web_https_entry else ''
MCP_RAG_WEB_HTTPS_PROXY_PEERS = _web_https_entry[2] if _web_https_entry else ()
if _web_https_entry:
    if (not os.environ.get('MCP_RAG_SECRET_KEY') or len(SECRET_KEY) < 50 or len(set(SECRET_KEY)) < 5
            or SECRET_KEY.startswith(('local-only-', 'django-insecure-'))):
        raise ImproperlyConfigured('A strong deployment secret is required for the HTTPS entry')
    ALLOWED_HOSTS = [_web_https_entry[1]]
    CSRF_TRUSTED_ORIGINS = [MCP_RAG_WEB_HTTPS_ORIGIN]
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    USE_X_FORWARDED_HOST = False
    MIDDLEWARE = ['config.https_entry.TrustedHTTPSProxyMiddleware', *MIDDLEWARE]
    # The IP entry uses a temporary, explicitly untrusted certificate. Do not
    # persist a long-lived HSTS/preload commitment on the user's browser.
    SECURE_HSTS_SECONDS = 0
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False
USE_TZ = True
TIME_ZONE = 'Asia/Shanghai'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
DATA_UPLOAD_MAX_MEMORY_SIZE = 16 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024
MCP_RAG_MAX_UPLOAD_BYTES = positive_setting('MCP_RAG_MAX_UPLOAD_BYTES', 250 * 1024 * 1024)
MCP_RAG_MAX_EXPORT_BYTES = positive_setting('MCP_RAG_MAX_EXPORT_BYTES', 512 * 1024 * 1024)
MCP_RAG_MAX_TRAINING_ARTIFACT_BYTES = positive_setting('MCP_RAG_MAX_TRAINING_ARTIFACT_BYTES', 64 * 1024 * 1024 * 1024)
MCP_RAG_TRAINING_LOCAL_EXECUTION_ENABLED = LOCAL_MODE and os.environ.get('MCP_RAG_TRAINING_LOCAL_EXECUTION_ENABLED') == '1'
MCP_RAG_TRAINING_EXECUTION_TIMEOUT_SECONDS = positive_setting('MCP_RAG_TRAINING_EXECUTION_TIMEOUT_SECONDS', 5)
MCP_RAG_TRAINING_LOCAL_DELAY_SECONDS = int(os.environ.get('MCP_RAG_TRAINING_LOCAL_DELAY_SECONDS', '0'))
if not 1 <= MCP_RAG_TRAINING_EXECUTION_TIMEOUT_SECONDS <= 60 or not 0 <= MCP_RAG_TRAINING_LOCAL_DELAY_SECONDS <= 30:
    raise ImproperlyConfigured('Training synthetic execution limits are out of range')
MCP_RAG_KB_UPLOAD_QUOTA_BYTES = positive_setting('MCP_RAG_KB_UPLOAD_QUOTA_BYTES', 10 * MCP_RAG_MAX_UPLOAD_BYTES)
MCP_RAG_WORKSPACE_SYSTEM_UPLOAD_BYTES = positive_setting('MCP_RAG_WORKSPACE_SYSTEM_UPLOAD_BYTES', MCP_RAG_KB_UPLOAD_QUOTA_BYTES)
MCP_RAG_WORKSPACE_USER_UPLOAD_BYTES = positive_setting('MCP_RAG_WORKSPACE_USER_UPLOAD_BYTES', MCP_RAG_MAX_UPLOAD_BYTES)
MCP_RAG_WORKSPACE_QA_CONCURRENCY = positive_setting('MCP_RAG_WORKSPACE_QA_CONCURRENCY', 5)
MCP_RAG_UPLOAD_IDLE_TIMEOUT_SECONDS = positive_setting('MCP_RAG_UPLOAD_IDLE_TIMEOUT_SECONDS', 86400)
MCP_RAG_MAX_ARCHIVE_EXPANDED_BYTES = positive_setting(
    'MCP_RAG_MAX_ARCHIVE_EXPANDED_BYTES', 1024 * 1024 * 1024)
MCP_RAG_MAX_ARCHIVE_RATIO = positive_setting('MCP_RAG_MAX_ARCHIVE_RATIO', 100)
MCP_RAG_MAX_ARCHIVE_ENTRIES = positive_setting('MCP_RAG_MAX_ARCHIVE_ENTRIES', 5000)
MCP_RAG_MAX_PDF_PAGES = positive_setting('MCP_RAG_MAX_PDF_PAGES', 500)
MCP_RAG_MAX_PDF_PIXELS = positive_setting('MCP_RAG_MAX_PDF_PIXELS', 20_000_000)
MCP_RAG_PARSE_INPUT_BYTES = positive_setting(
    'MCP_RAG_PARSE_INPUT_BYTES', MCP_RAG_MAX_UPLOAD_BYTES)
MCP_RAG_PARSE_OUTPUT_BYTES = positive_setting(
    'MCP_RAG_PARSE_OUTPUT_BYTES', 2 * 1024 * 1024 * 1024)
MCP_RAG_PIPELINE_RESERVE_GIB = positive_setting('MCP_RAG_PIPELINE_RESERVE_GIB', 15)
MCP_RAG_PARSE_TIMEOUT_SECONDS = positive_setting('MCP_RAG_PARSE_TIMEOUT_SECONDS', 300)
MCP_RAG_DOC_CONVERSION_ROOT = os.environ.get('MCP_RAG_DOC_CONVERSION_ROOT', '')
MCP_RAG_DOC_CONVERTER_IMAGE = os.environ.get('MCP_RAG_DOC_CONVERTER_IMAGE', '')
MCP_RAG_MINERU_MAX_FILE_PAGES = positive_setting('MCP_RAG_MINERU_MAX_FILE_PAGES', 200)
MCP_RAG_MINERU_MAX_FILE_BYTES = positive_setting('MCP_RAG_MINERU_MAX_FILE_BYTES', 32 * 1024 * 1024)
MCP_RAG_MINERU_DAILY_PAGE_LIMIT = positive_setting('MCP_RAG_MINERU_DAILY_PAGE_LIMIT', 200)
MCP_RAG_MINERU_TIMEOUT_SECONDS = positive_setting('MCP_RAG_MINERU_TIMEOUT_SECONDS', 240)
MCP_RAG_MINERU_LOCAL_API_URL = os.environ.get('MCP_RAG_MINERU_LOCAL_API_URL', '').strip()
try:
    MCP_RAG_MINERU_ALLOWED_KB_IDS = tuple(
        int(value.strip()) for value in os.environ.get('MCP_RAG_MINERU_ALLOWED_KB_IDS', '').split(',')
        if value.strip())
    if any(value < 1 for value in MCP_RAG_MINERU_ALLOWED_KB_IDS):
        raise ValueError
except ValueError as error:
    raise ImproperlyConfigured('MCP_RAG_MINERU_ALLOWED_KB_IDS must contain positive integer IDs') from error
MCP_RAG_MAX_OUTBOX_ATTEMPTS = positive_setting('MCP_RAG_MAX_OUTBOX_ATTEMPTS', 5)
MCP_RAG_SEARCH_FANOUT_WORKERS = positive_setting('MCP_RAG_SEARCH_FANOUT_WORKERS', 4)
if MCP_RAG_SEARCH_FANOUT_WORKERS > 16:
    raise ImproperlyConfigured('MCP_RAG_SEARCH_FANOUT_WORKERS must not exceed 16')
MCP_RAG_EXECUTION_TIMEOUT_SECONDS = 36_000
MCP_RAG_SEARCH_FANOUT_TIMEOUT_SECONDS = positive_setting(
    'MCP_RAG_SEARCH_FANOUT_TIMEOUT_SECONDS', MCP_RAG_EXECUTION_TIMEOUT_SECONDS)
MCP_RAG_SEARCH_BRANCH_TIMEOUT_SECONDS = positive_setting(
    'MCP_RAG_SEARCH_BRANCH_TIMEOUT_SECONDS', MCP_RAG_EXECUTION_TIMEOUT_SECONDS)
if max(MCP_RAG_SEARCH_FANOUT_TIMEOUT_SECONDS, MCP_RAG_SEARCH_BRANCH_TIMEOUT_SECONDS) > MCP_RAG_EXECUTION_TIMEOUT_SECONDS:
    raise ImproperlyConfigured('Search deadlines cannot exceed the execution budget')
if os.environ.get('MCP_RAG_RETRIEVAL_INDEX_BACKEND', 'milvus').strip().lower() != 'milvus':
    raise ImproperlyConfigured('MCP_RAG_RETRIEVAL_INDEX_BACKEND must be milvus')
MCP_RAG_RETRIEVAL_MILVUS_URL = os.environ.get('MCP_RAG_RETRIEVAL_MILVUS_URL', '').strip()
MCP_RAG_RETRIEVAL_MILVUS_TOKEN = os.environ.get('MCP_RAG_RETRIEVAL_MILVUS_TOKEN', '')
if 'MCP_RAG_RETRIEVAL_MILVUS_TOKEN_FILE' in os.environ:
    if 'MCP_RAG_RETRIEVAL_MILVUS_TOKEN' in os.environ:
        raise ImproperlyConfigured('Configure only one Milvus token source')
    try:
        _milvus_token_path = Path(os.environ['MCP_RAG_RETRIEVAL_MILVUS_TOKEN_FILE'])
        if not _milvus_token_path.is_absolute() or not _milvus_token_path.is_file():
            raise ValueError
        with _milvus_token_path.open('rb') as _milvus_token_file:
            _milvus_token = _milvus_token_file.read(2049)
        if (len(_milvus_token) > 2048 or not (token := _milvus_token.rstrip(b'\r\n'))
                or any(value < 33 or value > 126 for value in token)):
            raise ValueError
        MCP_RAG_RETRIEVAL_MILVUS_TOKEN = token.decode('ascii')
    except (OSError, ValueError):
        raise ImproperlyConfigured('Milvus token file must contain a nonblank ASCII token') from None
MCP_RAG_KB_MODEL_TOKEN_BUDGET = positive_setting('MCP_RAG_KB_MODEL_TOKEN_BUDGET', 81920)
MCP_RAG_CLAMD_SOCKET_PATH = os.environ.get('MCP_RAG_CLAMD_SOCKET_PATH', '')
MCP_RAG_CLAMD_TIMEOUT_SECONDS = positive_setting('MCP_RAG_CLAMD_TIMEOUT_SECONDS', 60)
MCP_RAG_CLAMD_MAX_STREAM_BYTES = positive_setting('MCP_RAG_CLAMD_MAX_STREAM_BYTES', MCP_RAG_MAX_UPLOAD_BYTES)
MCP_RAG_MODEL_ENDPOINT = os.environ.get('MCP_RAG_MODEL_ENDPOINT', '')
MCP_RAG_MODEL_ALLOWED_PUBLIC_ORIGINS = tuple(value.strip() for value in
    os.environ.get('MCP_RAG_MODEL_ALLOWED_PUBLIC_ORIGINS', '').split(',') if value.strip())
# Each entry is an exact HTTPS origin including the port.
if any(not re.fullmatch(r'https://[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+:[0-9]{1,5}', origin)
       for origin in MCP_RAG_MODEL_ALLOWED_PUBLIC_ORIGINS):
    raise ImproperlyConfigured('Unsupported public model origin')
MCP_RAG_MODEL_PROVIDER = os.environ.get('MCP_RAG_MODEL_PROVIDER', 'vllm')
MCP_RAG_MODEL_NAME = os.environ.get('MCP_RAG_MODEL_NAME', '')
MCP_RAG_MODEL_REVISION = os.environ.get('MCP_RAG_MODEL_REVISION', '')
MCP_RAG_MODEL_QUANTIZATION = os.environ.get('MCP_RAG_MODEL_QUANTIZATION', '')
MCP_RAG_MODEL_TOKENIZER_VERSION = os.environ.get('MCP_RAG_MODEL_TOKENIZER_VERSION', '')
MCP_RAG_MODEL_TOKEN = os.environ.get('MCP_RAG_MODEL_TOKEN', '')
MCP_RAG_MODEL_TIMEOUT_SECONDS = positive_setting('MCP_RAG_MODEL_TIMEOUT_SECONDS', 60)
# Context budgeting, inventory batching and latency controls.
MCP_RAG_EVIDENCE_CONTEXT_MAX_CHARS = positive_setting('MCP_RAG_EVIDENCE_CONTEXT_MAX_CHARS', 48000)
MCP_RAG_INVENTORY_MAX_BATCH_CHARS = positive_setting('MCP_RAG_INVENTORY_MAX_BATCH_CHARS', 12000)
MCP_RAG_INVENTORY_PARALLEL_BATCHES = (
    os.environ.get('MCP_RAG_INVENTORY_PARALLEL_BATCHES', '1').strip().lower() in {'1', 'true', 'yes'})
MCP_RAG_DIRECT_ENABLE_THINKING = (
    os.environ.get('MCP_RAG_DIRECT_ENABLE_THINKING', '0').strip().lower() in {'1', 'true', 'yes'})
# Compose enables planning. Each installation still supplies its own model binding.
MCP_RAG_AGENT_MODEL_PLANNER_ENABLED = (
    os.environ.get('MCP_RAG_AGENT_MODEL_PLANNER_ENABLED') == '1')
MCP_RAG_LOCAL_SCREENING_SCHEDULE_ENABLED = (
    os.environ.get('MCP_RAG_LOCAL_SCREENING_SCHEDULE_ENABLED') == '1')
MCP_RAG_INGESTION_DELIVERY_LIMIT = positive_setting('MCP_RAG_INGESTION_DELIVERY_LIMIT', 100)
MCP_RAG_INGESTION_TOKENIZER_FILE = os.environ.get('MCP_RAG_INGESTION_TOKENIZER_FILE', '')
MCP_RAG_INGESTION_TOKENIZER_SOURCE = os.environ.get('MCP_RAG_INGESTION_TOKENIZER_SOURCE', '')
MCP_RAG_INGESTION_TOKENIZER_REVISION = os.environ.get('MCP_RAG_INGESTION_TOKENIZER_REVISION', '')
MCP_RAG_INGESTION_TOKENIZER_SHA256 = os.environ.get('MCP_RAG_INGESTION_TOKENIZER_SHA256', '')
CELERY_BROKER_URL = os.environ.get('MCP_RAG_CELERY_BROKER_URL', 'memory://' if LOCAL_MODE else '')
if not CELERY_BROKER_URL:
    raise ImproperlyConfigured('MCP_RAG_CELERY_BROKER_URL is required')
broker_endpoint = urlparse(CELERY_BROKER_URL)
if not (LOCAL_MODE and broker_endpoint.scheme == 'memory') and not (
        broker_endpoint.scheme in {'redis', 'rediss'}
        and _private_endpoint_host(broker_endpoint.hostname)
        and not broker_endpoint.fragment):
    raise ImproperlyConfigured('A private Redis broker is required')
MCP_RAG_PARSE_SERVICE_ACCOUNT_ID = positive_setting('MCP_RAG_PARSE_SERVICE_ACCOUNT_ID', 1) if os.environ.get('MCP_RAG_PARSE_SERVICE_ACCOUNT_ID') else None
MCP_RAG_PARSE_SERVICE_CREDENTIAL_REVISION = positive_setting('MCP_RAG_PARSE_SERVICE_CREDENTIAL_REVISION', 1) if os.environ.get('MCP_RAG_PARSE_SERVICE_CREDENTIAL_REVISION') else None
MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID = positive_setting('MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID', 1) if os.environ.get('MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID') else None
MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION = positive_setting('MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION', 1) if os.environ.get('MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION') else None
# Nightly knowledge-graph extraction by the admin-configured 'graph' model.
MCP_RAG_GRAPH_NIGHTLY_ENABLED = MCP_RAG_KNOWLEDGE_GRAPH_ENABLED and os.environ.get('MCP_RAG_GRAPH_NIGHTLY_ENABLED') == '1'
if MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
    MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID = (positive_setting('MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID', 1)
        if os.environ.get('MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID') else None)
    MCP_RAG_GRAPH_EXTRACT_SERVICE_CREDENTIAL_REVISION = (positive_setting('MCP_RAG_GRAPH_EXTRACT_SERVICE_CREDENTIAL_REVISION', 1)
        if os.environ.get('MCP_RAG_GRAPH_EXTRACT_SERVICE_CREDENTIAL_REVISION') else None)
    MCP_RAG_GRAPH_EXTRACT_CONCURRENCY = positive_setting('MCP_RAG_GRAPH_EXTRACT_CONCURRENCY', 10)
# Optional self-hosted SearXNG on a loopback or private address.
MCP_RAG_WEB_SEARCH_URL = os.environ.get('MCP_RAG_WEB_SEARCH_URL', '').strip()
MCP_RAG_WEB_SEARCH_ENGINES = os.environ.get('MCP_RAG_WEB_SEARCH_ENGINES', '').strip()
MCP_RAG_WEB_READ_PAGES = os.environ.get('MCP_RAG_WEB_READ_PAGES', '0').strip().lower() in {'1', 'true', 'yes'}
MCP_RAG_WEB_DNS_SERVER = os.environ.get('MCP_RAG_WEB_DNS_SERVER', '').strip()
MCP_RAG_WEB_DNS_SOURCE = os.environ.get('MCP_RAG_WEB_DNS_SOURCE', '').strip()
# Authenticated physical deletion machine (scope documents.delete_core).
MCP_RAG_DELETION_SERVICE_ACCOUNT_ID = positive_setting('MCP_RAG_DELETION_SERVICE_ACCOUNT_ID', 1) if os.environ.get('MCP_RAG_DELETION_SERVICE_ACCOUNT_ID') else None
MCP_RAG_DELETION_SERVICE_CREDENTIAL_REVISION = positive_setting('MCP_RAG_DELETION_SERVICE_CREDENTIAL_REVISION', 1) if os.environ.get('MCP_RAG_DELETION_SERVICE_CREDENTIAL_REVISION') else None
MCP_RAG_DEPLOYMENT_ID = os.environ.get('MCP_RAG_DEPLOYMENT_ID', 'local')[:64]
# Reuse the admitted private Redis; task truth and access checks stay in PostgreSQL.
# The default cache retains Django's existing process-local behaviour.
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
CACHES['task_status'] = {
    'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    'KEY_PREFIX': 'mra:task-status:' + MCP_RAG_DEPLOYMENT_ID, 'TIMEOUT': 60,
}
if broker_endpoint.scheme in {'redis', 'rediss'}:
    CACHES['task_status'].update(
        BACKEND='django.core.cache.backends.redis.RedisCache', LOCATION=CELERY_BROKER_URL,
        OPTIONS={'socket_connect_timeout': 0.25, 'socket_timeout': 0.25,
                 **({'ssl_cert_reqs': ssl.CERT_REQUIRED} if broker_endpoint.scheme == 'rediss' else {})})
CELERY_BROKER_CONNECTION_TIMEOUT = 3
CELERY_BROKER_TRANSPORT_OPTIONS = {
    'socket_connect_timeout': 3, 'socket_timeout': 3,
    'visibility_timeout': MCP_RAG_PARSE_TIMEOUT_SECONDS + 60,
}
CELERY_BROKER_USE_SSL = {'ssl_cert_reqs': ssl.CERT_REQUIRED} if CELERY_BROKER_URL.startswith('rediss://') else None
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_TASK_IGNORE_RESULT = True
CELERY_RESULT_BACKEND = None
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TASK_PUBLISH_RETRY = False
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_WORKER_CONCURRENCY = 1
# A pool-wide time limit would also kill classification, screening and graph
# generation. Apply the original parse limits only to the non-generating jobs.
CELERY_TASK_ANNOTATIONS = {
    name: {'soft_time_limit': MCP_RAG_PARSE_TIMEOUT_SECONDS + 10, 'time_limit': MCP_RAG_PARSE_TIMEOUT_SECONDS + 15}
    for name in ('ingestion.check_upload_progress', 'ingestion.parse', 'ingestion.reconcile',
                 'documents.notify_approvals', 'documents.reconcile_upload_classification',
                 'documents.warm_docx_prefix', 'operations.run_backup_attempt', 'operations.reconcile_backups')
}
CELERY_ENABLE_UTC = True
CELERY_TIMEZONE = 'UTC'
CELERY_BEAT_SCHEDULE = {
    'reconcile-ingestion': {'task': 'ingestion.reconcile', 'schedule': 30.0},
    'reconcile-upload-classification': {'task': 'documents.reconcile_upload_classification', 'schedule': 30.0},
    'reconcile-optional-backups': {'task': 'operations.reconcile_backups', 'schedule': 60.0},
}
# Samples need a dedicated worker so long business or graph tasks do not leave
# model calls blocked on stale resource observations.
RESOURCE_SAMPLE_EXPIRES_SECONDS = 10
CELERY_TASK_ROUTES = {'operations.collect_resource_pressure': {'queue': 'mra-resource'}}
if MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
    CELERY_TASK_ROUTES.update({
        'knowledge_graph.extract_published': {'queue': 'mra-graph'},
        'knowledge_graph.extract_nightly': {'queue': 'mra-graph'},
    })
if MCP_RAG_RESOURCE_PRESSURE_COLLECTOR:
    CELERY_BEAT_SCHEDULE['collect-resource-pressure'] = {
        'task': 'operations.collect_resource_pressure', 'schedule': 10.0,
        'options': {'queue': 'mra-resource', 'expires': RESOURCE_SAMPLE_EXPIRES_SECONDS}}
if MCP_RAG_GRAPH_NIGHTLY_ENABLED:
    from celery.schedules import crontab
    # Wake the graph queue at 22:00 Asia/Shanghai. Beat runs in UTC.
    CELERY_BEAT_SCHEDULE['extract-knowledge-graph'] = {
        'task': 'knowledge_graph.extract_nightly', 'schedule': crontab(minute=0, hour=14)}
MCP_RAG_OBJECT_ROOT = os.environ.get('MCP_RAG_OBJECT_ROOT', '')
MCP_RAG_EVIDENCE_WORKFLOW_ENABLED = os.environ.get('MCP_RAG_EVIDENCE_WORKFLOW_ENABLED', '1' if LOCAL_MODE else '0') == '1'
if not MCP_RAG_OBJECT_ROOT:
    if not LOCAL_MODE:
        raise ImproperlyConfigured('MCP_RAG_OBJECT_ROOT is required')
    MCP_RAG_OBJECT_ROOT = str(LOCAL_DIR / 'objects')
MCP_RAG_DISK_LOCK_ROOT = os.environ.get('MCP_RAG_DISK_LOCK_ROOT', '')
MCP_RAG_DISK_FREE_FLOOR_BYTES = positive_setting('MCP_RAG_DISK_FREE_FLOOR_BYTES', 256 * 1024 * 1024)
MCP_RAG_BACKUP_ROOT = os.environ.get('MCP_RAG_BACKUP_ROOT', '')
MCP_RAG_BACKUP_SOURCE_ID = os.environ.get('MCP_RAG_BACKUP_SOURCE_ID', '')
try:
    MCP_RAG_BACKUP_TARGET_PROFILES = json.loads(os.environ.get('MCP_RAG_BACKUP_TARGET_PROFILES', '[]'))
except ValueError:
    # An invalid optional-backup configuration closes backup admission; the
    # core application remains available with its existing persistence.
    MCP_RAG_BACKUP_TARGET_PROFILES = None
MCP_RAG_BACKUP_RUNTIME_MANIFEST = os.environ.get('MCP_RAG_BACKUP_RUNTIME_MANIFEST', '')
MCP_RAG_BACKUP_SEALING_KEY_FILE = os.environ.get('MCP_RAG_BACKUP_SEALING_KEY_FILE', '')
MCP_RAG_BACKUP_SEALING_KEY_ID = os.environ.get('MCP_RAG_BACKUP_SEALING_KEY_ID', '')
MCP_RAG_BACKUP_SSH_EXECUTABLE = os.environ.get('MCP_RAG_BACKUP_SSH_EXECUTABLE', '')
