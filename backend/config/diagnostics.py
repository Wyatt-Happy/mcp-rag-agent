"""HTTP and task correlation, independent of Django identity and Celery delivery state."""
import sys

from celery.signals import before_task_publish, task_failure, task_postrun, task_prerun
from django.core.signals import got_request_exception

from agent_runtime.diagnostics import Fault, report_failure, request_id, trace_request

_TASK_NAMESPACES = ('ingestion.', 'documents.', 'retrieval.', 'knowledge_graph.', 'reviews.', 'operations.')
_HEADER = 'mra_request_id'


@before_task_publish.connect(weak=False)
def attach_request_id(sender=None, headers=None, **kwargs):
    if isinstance(sender, str) and sender.startswith(_TASK_NAMESPACES) and isinstance(headers, dict):
        headers.pop(_HEADER, None)
        if parent := request_id():
            headers[_HEADER] = parent


def _ours(task):
    from .celery import app
    return (getattr(task, 'app', None) is app and isinstance(task.name, str)
            and task.name.startswith(_TASK_NAMESPACES))


@task_prerun.connect(weak=False)
def _enter(task=None, **kwargs):
    if _ours(task):
        request = task.request
        context = trace_request((request.headers or {}).get(_HEADER))
        context.__enter__()
        request._mra_trace = context


@task_postrun.connect(weak=False)
def _exit(task=None, **kwargs):
    # Celery sends postrun in a finally clause, including on retry and exception.
    if _ours(task) and (context := getattr(task.request, '_mra_trace', None)) is not None:
        del task.request._mra_trace
        context.__exit__(None, None, None)


@task_failure.connect(weak=False)
def _task_failed(sender=None, exception=None, **kwargs):
    if _ours(sender) and isinstance(exception, Exception):
        fault = {'ingestion': Fault.PUBLISH, 'retrieval': Fault.INDEX, 'knowledge_graph': Fault.GRAPH}
        report_failure(fault.get(sender.name.partition('.')[0], Fault.EXECUTE), exception)


def _request_failed(**kwargs):
    # Django converts an exception into a 500 before it reaches the ASGI boundary.
    if (error := sys.exception()) is not None:
        report_failure(Fault.HTTP, error)


got_request_exception.connect(_request_failed, dispatch_uid='config.diagnostics.request_failed')
