"""Synthetic admission, source isolation and graph scheduling examples."""
from datetime import datetime, timezone
from io import StringIO
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch

from django.conf import settings
from django.db.models import Q
from django.test import SimpleTestCase, override_settings

from ingestion import pipeline_pressure, txt_batch
from model_gateway.gateway import GenerationStop
from retrieval import services


class WorkspacePipelineTests(SimpleTestCase):
    @override_settings(MCP_RAG_PIPELINE_RESERVE_GIB=15)
    def test_extra_work_needs_memory_headroom_and_an_idle_foreground(self):
        def busy(reading):
            info = StringIO(f'MemAvailable: {reading} kB\n')
            with patch.object(pipeline_pressure.Path, 'open', return_value=info):
                return pipeline_pressure._sample()

        threshold = 15 * 1024 * 1024
        with patch('conversation.models.ConversationRun.objects.filter') as runs:
            self.assertTrue(busy('unknown'))
            self.assertTrue(busy(threshold))
            runs.assert_not_called()
            runs.return_value.exists.return_value = True
            self.assertTrue(busy(threshold + 1))
            runs.return_value.exists.return_value = False
            self.assertFalse(busy(threshold + 1))

    def test_batching_requires_sufficient_cpu_and_flat_tokenized_text(self):
        config = {'tokenizer_snapshot': {'source': 'sample/tokenizer'}}
        with (patch.object(txt_batch, '_two_cpus', return_value=True) as capacity,
              patch.object(pipeline_pressure, 'interactive_busy', return_value=False) as busy):
            self.assertTrue(txt_batch.allow_batch(config, txt_batch.MIN_BYTES))
            self.assertFalse(txt_batch.allow_batch(config, txt_batch.MIN_BYTES - 1))
            self.assertFalse(txt_batch.allow_batch(dict(config, parent_chunk_size=256), txt_batch.MIN_BYTES))
            self.assertFalse(txt_batch.allow_batch({}, txt_batch.MIN_BYTES))
            busy.return_value = True
            self.assertFalse(txt_batch.allow_batch(config, txt_batch.MIN_BYTES))
            busy.return_value = False
            capacity.return_value = False
            self.assertFalse(txt_batch.allow_batch(config, txt_batch.MIN_BYTES))

    def test_short_batch_limits_apply_to_utf8_bytes_as_well_as_count(self):
        rows = ['芽' * 8192] * 6
        self.assertEqual(list(txt_batch._batches(rows, str)), [rows[:5], rows[5:]])
        rows = ['seed'] * 129
        self.assertEqual(list(txt_batch._batches(rows, str)), [rows[:128], rows[128:]])

    def test_only_short_plain_units_with_valid_offsets_take_the_fast_path(self):
        tokenizer = SimpleNamespace(encoder=Mock())
        batch = tokenizer.encoder.encode_batch
        result = SimpleNamespace(ids=[1], offsets=[(0, 4)])
        batch.return_value = [result]
        units = [('seed', False), ('table', True), ('a' * 40, False)]
        tokenize = txt_batch.TextTokenizer.batch_text_units
        self.assertEqual(list(tokenize(tokenizer, units, 8)),
                         [(*units[0], True), (*units[1], False), (*units[2], False)])
        batch.assert_called_once_with(['seed'], add_special_tokens=False)
        result.offsets = [(0, 5)]
        with self.assertRaisesRegex(ValueError, 'tokenizer_offsets_invalid'):
            list(tokenize(tokenizer, units, 8))

    def test_staged_parents_are_scoped_to_the_exact_parse_and_only_used_for_warming(self):
        child = SimpleNamespace(version_id=1, parse_artifact_id=2, parser_version='sample', parent_id='a')
        scope = Q(version_id=1, parse_artifact_id=2, parser_version='sample', chunk_id__in=['a'])
        with patch.object(services.ContentChunk.objects, 'filter') as query:
            query.return_value.select_related.return_value.only.return_value.order_by.return_value = []
            services._source_parent_rows([child])
            query.assert_called_once_with(scope, Q(is_current=True))
            query.reset_mock()
            services._source_parent_rows([child], staged_artifacts={2})
            query.assert_called_once_with(scope, Q(is_current=True) | Q(parse_artifact_id__in={2}))

    def test_cancelling_one_generation_does_not_interrupt_another(self):
        graph, chat = GenerationStop(), GenerationStop()
        with graph.transport() as extraction, chat.transport() as foreground:
            graph.set()
            self.assertTrue(extraction.closed.is_set())
            self.assertFalse(foreground.closed.is_set())
            with self.assertRaisesRegex(RuntimeError, 'model_stream_cancelled'):
                with graph.transport():
                    self.fail('Cancelled work must not start another request')


@skipUnless(settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED, 'Graph is optional')
class GraphWindowTests(SimpleTestCase):
    def test_beijing_window_includes_2200_and_excludes_0600(self):
        from knowledge_graph import window

        for hour, minute, left in ((13, 59, 0), (14, 0, 28800), (21, 59, 60), (22, 0, 0)):
            utc = datetime(2026, 1, 1, hour, minute, tzinfo=timezone.utc)
            with self.subTest(utc=utc), patch.object(window, 'now', return_value=utc):
                self.assertEqual(window.seconds_left(), left)
                if left:
                    window.require_open()
                else:
                    with self.assertRaisesRegex(window.Deferred, 'quiet_window_closed'):
                        window.require_open()

    def test_source_removal_clears_partial_batches_for_all_document_versions(self):
        from knowledge_graph import deletion

        source = SimpleNamespace(globally_blocked=True, workspace_deleted_at=None)
        with (patch.object(deletion.transaction, 'get_connection') as connection,
              patch.object(deletion.GraphExtraction.objects, 'filter') as runs,
              patch.object(deletion.GraphBatchReceipt.objects, 'filter') as receipts):
            connection.return_value.in_atomic_block = True
            for removed, reason in ((None, 'source_changed'), (object(), 'source_deleted')):
                source.workspace_deleted_at = removed
                deletion.stop_document_extractions(source)
                runs.assert_called_with(version__document=source)
                updates = runs.return_value.filter.return_value.update
                self.assertEqual([call.kwargs['error'] for call in updates.call_args_list], [reason, reason])
                receipts.assert_called_once_with(extraction__in=runs.return_value)
                receipts.return_value.delete.assert_called_once_with()
                receipts.reset_mock()
                runs.reset_mock()

    def test_status_distinguishes_paused_cancelled_and_failed(self):
        from knowledge_graph.sync_views import _status

        for error, expected in (('foreground_busy', 'paused'), ('quiet_window_closed', 'paused'),
                                ('source_deleted', 'cancelled'), ('operator_cancelled', 'cancelled'),
                                ('source_changed', 'failed')):
            self.assertEqual(_status(SimpleNamespace(status='failed', error=error)), expected)
