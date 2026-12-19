"""Fresh databases may omit the graph. Never silently detach an existing graph schema."""
from django.apps import AppConfig
from django.core.exceptions import ImproperlyConfigured
from django.db.backends.signals import connection_created


def verify_optional_schema(*, connection, **kwargs):
    if connection.alias != 'default':
        return
    try:
        _check_graph_absent(connection)
    except Exception:
        # A failed connection_created receiver can otherwise leave a usable handle
        # on the wrapper. A second request must run the same check.
        connection.close()
        raise


def _check_graph_absent(connection):
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute("""SELECT EXISTS (
                SELECT FROM pg_catalog.pg_class c
                WHERE c.relnamespace IN (SELECT oid FROM pg_catalog.pg_namespace
                                         WHERE nspname = ANY(current_schemas(false)))
                  AND starts_with(c.relname, 'knowledge_graph_') AND c.relkind IN ('r', 'p'))""")
            found = cursor.fetchone()[0]
    else:
        found = any(name.startswith('knowledge_graph_') for name in connection.introspection.table_names())
    if found:
        raise ImproperlyConfigured(
            'Graph tables already exist. Restore MCP_RAG_KNOWLEDGE_GRAPH_ENABLED=1 for this database. '
            'Disable only MCP_RAG_GRAPH_NIGHTLY_ENABLED to stop the scheduled job.')


class MinimalBackendConfig(AppConfig):
    name = 'config.optional_modules'

    def ready(self):
        connection_created.connect(verify_optional_schema, dispatch_uid='config.verify_optional_schema')
