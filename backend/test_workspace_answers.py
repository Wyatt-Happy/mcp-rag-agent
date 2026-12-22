"""Synthetic workspace examples. No model, document store or external service is needed."""
import json
from io import BytesIO
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch

from django.conf import settings
from django.core import signing
from django.test import SimpleTestCase

from agent_runtime import workspace_plan
from agent_runtime.execution import ExecutionSettings
from agent_runtime.gateway import ModelGateway
from conversation import file_inventory, turn_tasks
from conversation.history import _memory_turn
from model_gateway.gateway import HTTPModelClient


def _notes(count):
    return [SimpleNamespace(version=SimpleNamespace(document=SimpleNamespace(name='Field notes')),
                            text=f'Sample {number} describes a seed tray.')
            for number in range(1, count + 1)]


class WorkspaceAnswerTests(SimpleTestCase):
    def test_inventory_request_cannot_enable_external_tools_or_select_a_subset(self):
        question = 'Prepare a guide to the seed collection notes.'
        task = {'question': question, 'title': 'Garden', 'intent': 'inventory',
                'business': True, 'web': True, 'public_query': question, 'document_version_ids': [1]}
        tasks, receipt = workspace_plan.choose_structured_plan(
            json.dumps({'tasks': [task]}), question, has_history=False, web=True, business=True,
            document_version_ids=[1, 2])
        self.assertEqual(receipt['source'], 'model')
        self.assertIs(tasks[0]['inventory'], True)
        self.assertTrue(tasks[0].keys().isdisjoint({'business', 'web', 'public_query', 'document_version_ids'}))
        self.assertEqual(workspace_plan.public_task(tasks[0]), {
            'task_id': 1, 'question': question, 'title': 'Garden', 'intent': 'retrieve', 'status': 'pending'})

    def test_same_names_keep_distinct_citations_beyond_the_regular_search_limit(self):
        chunks = _notes(19)
        pages = list(file_inventory.description_batches('Build a reading guide.', chunks, None))
        self.assertEqual([len(schema['required']) for _, schema in pages], [6, 6, 6, 1])
        parts = []
        for _, schema in pages:
            raw = json.dumps({key: f'Tray {key}' for key in schema['required']})
            summaries = file_inventory.checked_summaries(raw, schema, chunks)
            parts.append(file_inventory.render_batch(summaries, schema, chunks, gaps=False))
        answer = ''.join(parts)
        for number in range(1, len(chunks) + 1):
            self.assertEqual(answer.count(f'Tray {number} [{number}]'), 1)

    def test_repair_uses_only_rejected_sources_and_falls_back_to_their_own_passages(self):
        chunks = _notes(2)
        _, schema = next(file_inventory.description_batches('Summarize the notebooks.', chunks, None))
        checked = file_inventory.checked_summaries
        self.assertEqual(checked('{"1":"ok","1":"extra","2":"ok"}', schema, chunks), {})
        self.assertEqual(checked('{"1":"ok"}', schema, chunks), {})
        summaries = checked('{"1":"Tray 1","2":"Tray 91"}', schema, chunks)
        self.assertEqual(summaries, {'1': 'Tray 1'})
        prompt, retry = file_inventory.repair_request(['2'], chunks, None)
        self.assertNotIn(chunks[0].text, prompt)
        self.assertIn(chunks[1].text, prompt)
        self.assertEqual(checked('{"2":"Invented [1]"}', retry, chunks), {})
        answer = file_inventory.render_batch(summaries, schema, chunks, gaps=True)
        self.assertNotIn('91', answer)
        self.assertIn(chunks[1].text, answer)
        self.assertTrue(answer.endswith('[2]'))

    def test_only_prompt_memory_shortens_a_long_reply(self):
        answer = 'Opening' + 'x' * 50000 + 'Closing'
        turn = {'question': 'Describe the seed trays.', 'answer': answer}
        compact, used = _memory_turn(turn, 512, latest=True)
        self.assertEqual(compact['question'], turn['question'])
        self.assertLessEqual(used, 512)
        self.assertTrue(compact['answer'].startswith('Opening'))
        self.assertTrue(compact['answer'].endswith('Closing'))
        self.assertEqual(turn['answer'], answer)

    def test_accounting_accepts_old_events_and_caps_recovery_charges(self):
        run = SimpleNamespace(task_kind='qa', scope_snapshot={'bounds': {'route_token_budget': 10}},
                              token_budget=100, events=Mock())
        run.events.filter.return_value = [SimpleNamespace(payload={'max_tokens': 20}),
                                          SimpleNamespace(payload={'accounting_tokens': 30})]
        self.assertEqual(turn_tasks.dispatched_budget(run), 60)
        run.events.filter.return_value.append(SimpleNamespace(payload={'accounting_tokens': 70, 'recovery': True}))
        self.assertEqual(turn_tasks.dispatched_budget(run), 100)

    def test_default_generation_and_explicit_limits_are_distinct(self):
        self.assertIsNone(ExecutionSettings().timeout_seconds)
        self.assertGreater(ExecutionSettings().operation_timeout_seconds, 0)
        for provider in ('vllm', 'ollama'):
            client = HTTPModelClient('http://localhost', provider=provider, model='sample')
            default = client._payload('Seed notes', None, True)
            self.assertNotIn('max_tokens', default)
            self.assertNotIn('num_predict', default.get('options', {}))
            explicit = client._payload('Seed notes', 73, True)
            value = explicit['max_tokens'] if provider == 'vllm' else explicit['options']['num_predict']
            self.assertEqual(value, 73)
        model = ModelGateway('http://localhost', 'sample')
        reply = {'choices': [{'message': {'content': 'Sprout'}, 'finish_reason': 'stop'}]}
        with patch.object(model, '_post') as post:
            response = post.return_value.__enter__.return_value
            for limit in (None, 73):
                response.response = BytesIO(json.dumps(reply).encode())
                self.assertEqual(model.complete('Seed notes', max_tokens=limit), 'Sprout')
                payload = json.loads(post.call_args.args[0])
                self.assertEqual('max_tokens' in payload, limit is not None)
                self.assertEqual(payload.get('max_tokens'), limit)

    @skipUnless(settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED, 'Graph is optional')
    def test_legacy_graph_batch_must_still_have_the_expected_signed_input(self):
        from knowledge_graph import batch_receipts

        old = signing.dumps({'stamp': 'previous', 'entities': [], 'relations': [], 'dropped': 0, 'usage': {}},
                            salt=batch_receipts._SALT)
        with patch.object(batch_receipts.GraphBatchReceipt.objects, 'filter') as query:
            query.return_value.iterator.return_value = [
                SimpleNamespace(number=n, payload=payload)
                for n, payload in enumerate((old, old + 'invalid', old), 1)]
            pending = {i: ([], 'current') for i in (1, 2, 3)}
            self.assertEqual(batch_receipts.restore_batches(object(), pending), {})
            restored = batch_receipts.restore_batches(
                object(), pending, previous_stamp=lambda n, batch: 'previous' if n < 3 else 'changed')
            self.assertEqual(set(restored), {1})
