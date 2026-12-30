"""Tests for latency, keep-alive pooling, retrieval dedup and context batching optimizations."""
from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Barrier, Event, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from conversation import answer_generation, automatic_scope, context_budget, evidence_prompt, file_inventory
from conversation.views import _AsyncEventStream, _allow_concurrent_stream_threads
from model_gateway import gateway as model_gateway
from retrieval import embedding_pipeline, milvus_backend, services as retrieval_services


def _chunk(pk, version_id, text, *, parent_text='', name='Spec.docx'):
    return SimpleNamespace(
        pk=pk,
        version_id=version_id,
        chunk_id=f'c-{pk}',
        evidence_reference=f'ref-{pk}',
        parse_artifact_id=1,
        text=text,
        parent_text=parent_text,
        section_path=['Chapter 1'],
        context_header='',
        locator={},
        table_data=None,
        retrieval_list_coverage='',
        version=SimpleNamespace(pk=version_id, standard_number='',
                                document=SimpleNamespace(name=name, standard_number='')),
    )


class ContextBudgetAndBatchingTests(SimpleTestCase):
    def test_parent_context_deduplication_preserves_verbatim_text_and_single_doc_reuse(self):
        shared_parent = '父级章节背景说明：' + ('甲' * 1800)
        # Single-version single-chunk (evidence_reuse path): byte-identical to raw parent_text.
        single = [_chunk(1, 10, '条款正文A。', parent_text=shared_parent)]
        self.assertEqual(context_budget.compact_evidence_contexts(single), [shared_parent])

        # Sibling chunks from the same version sharing identical parent_text are deduplicated.
        siblings = [
            _chunk(1, 10, '条款正文1。', parent_text=shared_parent),
            _chunk(2, 10, '条款正文2。', parent_text=shared_parent),
            _chunk(3, 10, '条款正文3。', parent_text=shared_parent),
            _chunk(4, 11, '另一文档正文。', parent_text=shared_parent, name='Other.docx'),
        ]
        compacted = context_budget.compact_evidence_contexts(siblings, max_total_chars=48000)
        self.assertEqual(compacted[0], shared_parent)
        self.assertEqual(compacted[1], '同[1]父级上下文')
        self.assertEqual(compacted[2], '同[1]父级上下文')
        # Different version keeps its own parent_text even if content matches.
        self.assertEqual(compacted[3], shared_parent)

        numbered = answer_generation._numbered_evidence(siblings)
        rows = [json.loads(line.partition(' ')[2]) for line in numbered.splitlines()]
        self.assertEqual([row['text'] for row in rows], ['条款正文1。', '条款正文2。', '条款正文3。', '另一文档正文。'])
        self.assertEqual(rows[0]['context'], shared_parent)
        self.assertEqual(rows[1]['context'], '同[1]父级上下文')
        self.assertEqual(rows[2]['context'], '同[1]父级上下文')

        # Single-version single-chunk evidence still satisfies strict evidence_prompt._documents contract.
        single_numbered = answer_generation._numbered_evidence(single)
        self.assertEqual(evidence_prompt._documents(single_numbered), ['条款正文A。'])

    def test_parent_context_budget_trims_lowest_ranked_context_only(self):
        chunks = [
            _chunk(1, 1, '高相关原文1。', parent_text='A' * 1000),
            _chunk(2, 2, '中相关原文2。', parent_text='B' * 1000),
            _chunk(3, 3, '低相关原文3。', parent_text='C' * 1000),
        ]
        contexts = context_budget.compact_evidence_contexts(chunks, max_total_chars=1600)
        # Highest ranked keeps full parent; lowest ranked is trimmed first.
        self.assertEqual(len(contexts[0]), 1000)
        self.assertLess(len(contexts[2]), 1000)
        total = sum(len(c.text) for c in chunks) + sum(len(ctx) for ctx in contexts)
        self.assertLessEqual(total, 1600)
        # Verbatim chunk texts remain untouched.
        self.assertEqual([c.text for c in chunks], ['高相关原文1。', '中相关原文2。', '低相关原文3。'])

    def test_file_inventory_dual_budget_batching_and_adaptive_half_split(self):
        # Short files preserve exact 6-file batches ([6, 6, 6, 1] for 19 files).
        short_chunks = [_chunk(i, i, f'Short sample {i}.', name='Notes.txt') for i in range(1, 20)]
        short_pages = list(file_inventory.description_batches('Guide', short_chunks, None))
        self.assertEqual([len(schema['required']) for _, schema in short_pages], [6, 6, 6, 1])

        # Long 2500-char files split deterministically under max_batch_chars instead of overflowing.
        long_chunks = [_chunk(i, i, f'Doc{i}: ' + ('内' * 2490), name=f'F{i}.txt') for i in range(1, 7)]
        long_pages = list(file_inventory.description_batches('Guide', long_chunks, None, max_batch_chars=6000))
        self.assertEqual([schema['required'] for _, schema in long_pages], [['1', '2'], ['3', '4'], ['5', '6']])
        # Deterministic across repeated calls (required for reconnect prompt_sha).
        long_pages_again = list(file_inventory.description_batches('Guide', long_chunks, None, max_batch_chars=6000))
        self.assertEqual(long_pages, long_pages_again)

        # Full-batch failure triggers adaptive binary half-split without leaking sibling passages.
        halves = list(file_inventory.repair_batches(['1', '2', '3', '4'], long_chunks, None, split=True))
        self.assertEqual([schema['required'] for _, schema in halves], [['1', '2'], ['3', '4']])
        self.assertIn('Doc1:', halves[0][0])
        self.assertNotIn('Doc3:', halves[0][0])
        self.assertIn('Doc3:', halves[1][0])
        self.assertNotIn('Doc1:', halves[1][0])

    def test_continuation_budget_chars_prevents_overflow_on_large_prompts(self):
        self.assertEqual(
            context_budget.continuation_budget_chars('x' * 10000, 12000, max_prompt_chars=48000),
            12000,
        )
        self.assertEqual(
            context_budget.continuation_budget_chars('x' * 45000, 12000, max_prompt_chars=48000),
            3000,
        )
        # Never drops below min_tail_chars floor so continuation retains coherence.
        self.assertEqual(
            context_budget.continuation_budget_chars('x' * 50000, 12000, max_prompt_chars=48000, min_tail_chars=1024),
            1024,
        )


class RetrievalAndScopeLatencyTests(SimpleTestCase):
    def test_rerank_truncation_preserves_identity_headers_and_child_chunk_body(self):
        child_body = '第5.2.3条：设计压力不应低于 2.5 MPa，且安全阀起跳压力为 2.75 MPa。'
        huge_parent = '父级：' + ('冗长背景描述' * 800)
        search_text = '\n'.join([
            '文件：GB 50001-2026 规范.pdf',
            '版本：1',
            '标准编号：GB 50001-2026',
            '章节：第五章 / 5.2 压力要求',
            huge_parent,
            child_body,
        ])
        self.assertGreater(len(search_text), retrieval_services.RERANK_DOCUMENT_CHARS)
        truncated = retrieval_services._truncate_rerank_document(
            search_text, child_body, max_chars=retrieval_services.RERANK_DOCUMENT_CHARS)
        self.assertLessEqual(len(truncated), retrieval_services.RERANK_DOCUMENT_CHARS)
        # Document identity header AND complete verbatim child chunk body are both preserved.
        self.assertIn('文件：GB 50001-2026 规范.pdf', truncated)
        self.assertIn('标准编号：GB 50001-2026', truncated)
        self.assertTrue(truncated.endswith(child_body))

    def test_shared_query_vectors_coalesces_concurrent_fanout_embeddings(self):
        shared = retrieval_services._SharedQueryVectors()
        calls = 0
        barrier = Barrier(4)
        results = []

        def compute():
            nonlocal calls
            calls += 1
            return [0.25, 0.75]

        def worker():
            barrier.wait()
            vec = shared.get_or_compute((('v1', 2), 'hello'), compute)
            results.append(vec)

        threads = [Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.assertEqual(calls, 1)
        self.assertEqual(results, [[0.25, 0.75]] * 4)
        # Returned vectors are independent copies.
        results[0][0] = 9.0
        self.assertEqual(shared.get_or_compute((('v1', 2), 'hello'), compute), [0.25, 0.75])

        # Errors are not cached so subsequent retries can succeed.
        with self.assertRaises(RuntimeError):
            shared.get_or_compute((('v1', 2), 'fail'), lambda: (_ for _ in ()).throw(RuntimeError('boom')))
        self.assertEqual(shared.get_or_compute((('v1', 2), 'fail'), lambda: [1.0, 0.0]), [1.0, 0.0])

    def test_embedding_dependency_cancellation_throttles_db_but_observes_memory_cancel_immediately(self):
        cancel_event = Event()
        guard = embedding_pipeline._EmbeddingDependencyCancellation({'profile_id': 1}, cancel_event)
        fake_now = [100.0]
        fake_conn = SimpleNamespace(vendor='sqlite', ensure_connection=MagicMock(), close=MagicMock())
        with (patch.object(embedding_pipeline, 'monotonic', side_effect=lambda: fake_now[0]),
              patch('django.db.connections', {'default': fake_conn}),
              patch('model_gateway.configuration.snapshot_is_current', return_value=True) as snap):
            # First call hits DB; calls within 0.5s are throttled; after 0.5s hits DB again.
            self.assertFalse(guard.is_set())
            fake_now[0] = 100.05
            self.assertFalse(guard.is_set())
            fake_now[0] = 100.20
            self.assertFalse(guard.is_set())
            self.assertEqual(snap.call_count, 1)
            fake_now[0] = 100.55
            self.assertFalse(guard.is_set())
            self.assertEqual(snap.call_count, 2)
            # In-memory cancellation is observed immediately even inside the throttle window.
            cancel_event.set()
            fake_now[0] = 100.60
            self.assertTrue(guard.is_set())
            self.assertEqual(snap.call_count, 2)

    def test_single_library_structured_route_skips_llm_call(self):
        cfg = {'provider': 'vllm', 'model': 'sample', 'endpoint': 'http://127.0.0.1:8080'}
        client = model_gateway.HTTPModelClient('http://127.0.0.1:8080', provider='vllm', model='sample')
        client.configuration = dict(cfg)
        run = SimpleNamespace(
            pk=42,
            task_kind='qa',
            scope_mode='auto',
            question='查一下安全阀压力',
            concurrency_generation=1,
            model_configuration=dict(cfg),
            scope_snapshot={'state': 'pending', 'candidate_ids': [7],
                            'bounds': dict(automatic_scope.AUTO_BOUNDS_V9)},
        )
        with (patch.object(automatic_scope, 'run_library_ids', return_value=[7]),
              patch.object(automatic_scope, 'run_version_ids', return_value=None),
              patch('conversation.services._check_run_guard', return_value=True),
              patch.object(automatic_scope, '_commit_automatic_scope', return_value='committed') as commit,
              patch('model_gateway.gateway.stream_generate') as stream_gen):
            result = automatic_scope.route_automatic_scope(
                object(), run, client, disconnected=Event(), planned_context={})
        self.assertEqual(result, 'committed')
        stream_gen.assert_not_called()
        selected = commit.call_args.args[2]
        routing = commit.call_args.args[3]
        self.assertEqual(selected, [7])
        self.assertEqual(routing['model_revision'], 'not_used')
        self.assertEqual(routing['prompt_version'], 'workspace-route-single/v1')


class KeepAliveAndConcurrencyTests(SimpleTestCase):
    def test_stream_transport_reuses_keep_alive_connection_and_discards_on_cancel(self):
        model_gateway._clear_connection_pool()
        accepted_sockets = set()

        class KeepAliveHandler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, format, *args):
                return

            def do_POST(self):
                accepted_sockets.add(self.connection.fileno())
                length = int(self.headers.get('Content-Length', '0'))
                _ = self.rfile.read(length)
                body = b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Connection', 'keep-alive')
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(('127.0.0.1', 0), KeepAliveHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_address[1]}/v1/chat/completions'
            for _ in range(3):
                transport = model_gateway._StreamTransport()
                response = transport.open(url, b'{}', {'Content-Type': 'application/json'}, 5)
                raw = response.read()
                self.assertIn(b'"ok"', raw)
                response.close()
                self.assertTrue(transport.release(response))
                transport.close()
            # All 3 sequential calls reused the exact same keep-alive socket.
            self.assertEqual(len(accepted_sockets), 1)
            # A cancelled transport must never release its socket back into the pool.
            cancelled_transport = model_gateway._StreamTransport()
            resp = cancelled_transport.open(url, b'{}', {'Content-Type': 'application/json'}, 5)
            _ = resp.read()
            resp.close()
            cancelled_transport.close()
            self.assertFalse(cancelled_transport.release(resp))
            with model_gateway._KEEP_ALIVE_POOL_LOCK:
                self.assertEqual(sum(len(b) for b in model_gateway._KEEP_ALIVE_POOL.values()), 0)
        finally:
            model_gateway._clear_connection_pool()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_milvus_keep_alive_pool_reuses_connection_and_recovers_from_stale_socket(self):
        with milvus_backend._MILVUS_POOL_LOCK:
            milvus_backend._MILVUS_POOL.clear()
        accepted_sockets = set()
        drop_next = {'value': False}

        class MilvusHandler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, format, *args):
                return

            def do_POST(self):
                if drop_next['value']:
                    drop_next['value'] = False
                    # Simulate a server-side idle timeout closing a pooled socket.
                    self.close_connection = True
                    return
                accepted_sockets.add(self.connection.fileno())
                length = int(self.headers.get('Content-Length', '0'))
                _ = self.rfile.read(length)
                body = b'{"code":0,"data":[{"id":"1","score":0.9}]}'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Connection', 'keep-alive')
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(('127.0.0.1', 0), MilvusHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            gen = SimpleNamespace(
                pk=1, knowledge_base_id=1, generation=1,
                created_at=datetime(2026, 12, 30, tzinfo=timezone.utc),
            )
            with override_settings(MCP_RAG_RETRIEVAL_MILVUS_URL=f'http://127.0.0.1:{server.server_address[1]}'):
                index = milvus_backend.MilvusIndex(gen)
                self.assertEqual(len(index._post('entities/hybrid_search', annsField='embedding')), 1)
                self.assertEqual(len(index._post('entities/hybrid_search', annsField='embedding')), 1)
                self.assertEqual(len(accepted_sockets), 1)
                # Now simulate stale pooled socket reset; transparent retry should succeed.
                drop_next['value'] = True
                self.assertEqual(len(index._post('entities/hybrid_search', annsField='embedding')), 1)
        finally:
            with milvus_backend._MILVUS_POOL_LOCK:
                for bucket in milvus_backend._MILVUS_POOL.values():
                    while bucket:
                        _, conn = bucket.popleft()
                        conn.close()
                milvus_backend._MILVUS_POOL.clear()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_async_event_stream_disables_thread_sensitive_outside_memory_sqlite(self):
        with patch.dict(settings.DATABASES, {'default': {'ENGINE': 'django.db.backends.postgresql', 'NAME': 'mra'}}):
            self.assertTrue(_allow_concurrent_stream_threads())
            stream = _AsyncEventStream(iter(()))
            self.assertFalse(stream._thread_sensitive)
        with patch.dict(settings.DATABASES, {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}):
            self.assertFalse(_allow_concurrent_stream_threads())
            stream = _AsyncEventStream(iter(()))
            self.assertTrue(stream._thread_sensitive)
