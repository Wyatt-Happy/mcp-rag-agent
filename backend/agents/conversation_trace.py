"""Text-free timing payloads for the existing conversation event stream."""

from time import monotonic


STEP_RESULTS = {'intent': {'retrieve', 'reuse', 'direct', 'web', 'mixed', 'fallback', 'failed'},
                'web_search': {'ok', 'failed'}}


def step_payload(step_id, started_at=None, *, result=None):
    if step_id not in {
        'intent', 'scope_resolution', 'retrieval', 'evidence_validation', 'web_search', 'answer_generation',
    }:
        raise ValueError('Invalid conversation step')
    payload = {
        'step_id': step_id,
        'status': 'started' if started_at is None else 'completed',
        'elapsed_ms': 0 if started_at is None else max(0, int((monotonic() - started_at) * 1000)),
    }
    # Only a completed intent / web search step names its outcome; it carries no question text.
    if step_id in STEP_RESULTS and started_at is not None:
        if result not in STEP_RESULTS[step_id]:
            raise ValueError('Invalid step result')
        payload['result'] = result
    elif result is not None:
        raise ValueError('Only a completed intent or web search step has a result')
    return payload
