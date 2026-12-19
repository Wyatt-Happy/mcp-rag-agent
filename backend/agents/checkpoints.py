"""Official checkpoint adapters over the existing database, never a cloud service."""
from contextlib import contextmanager
from threading import Lock

from django.conf import settings
from django.db import connection

from .services import AgentConflict


# LOCAL_MODE is a single-process preview; production uses a database advisory lock.
_LOCAL_EXECUTION_LOCK = Lock()


@contextmanager
def workflow_checkpointer(run_id, *, setup=False):
    if connection.vendor == 'postgresql':
        import psycopg
        from psycopg.rows import dict_row
        from langgraph.checkpoint.postgres import PostgresSaver
        params = connection.get_connection_params()
        params.pop('cursor_factory', None)
        params.update(autocommit=True, prepare_threshold=0, row_factory=dict_row)
        with psycopg.connect(**params) as checkpoint_connection:
            if not setup:
                with checkpoint_connection.cursor() as cursor:
                    cursor.execute('SELECT pg_try_advisory_lock(%s) AS acquired', (-run_id,))
                    if not cursor.fetchone()['acquired']:
                        raise AgentConflict('Workflow is already executing')
            saver = PostgresSaver(checkpoint_connection)
            if setup:
                saver.setup()
            yield saver
        return
    if not settings.LOCAL_MODE or connection.vendor != 'sqlite':
        raise RuntimeError('Agent checkpoints require PostgreSQL')
    from langgraph.checkpoint.sqlite import SqliteSaver
    if not _LOCAL_EXECUTION_LOCK.acquire(blocking=False):
        raise AgentConflict('Local workflow is already executing')
    try:
        # Use the existing local application database, not an additional data service.
        with SqliteSaver.from_conn_string(str(connection.settings_dict['NAME'])) as saver:
            yield saver
    finally:
        _LOCAL_EXECUTION_LOCK.release()
