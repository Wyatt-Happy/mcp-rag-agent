"""Synthetic workspace examples. No model, document store or external service is needed."""
import json
from io import BytesIO
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import Mock, patch

from django.conf import settings
from django.core import signing
from django.test import SimpleTestCase

from agent_runtime import workspace_delivery, workspace_plan
from agent_runtime.answer_review import WebLinkStream, verified_claim
from agent_runtime.answer_visibility import AnswerVisibility, strip_private_blocks
from agent_runtime.execution import ExecutionSettings
from agent_runtime.gateway import ModelGateway
from agent_runtime.web_sources import public_alternative, rank_web_results
from agent_runtime.workspace_graph import missing_versions
from agents import web_search_agent
from conversation import file_inventory, turn_tasks
from conversation.history import _memory_turn
from model_gateway.gateway import HTTPModelClient
from workspace_sdk.knowledge import merge_document_sources


def _notes(count):
    return [SimpleNamespace(version=SimpleNamespace(document=SimpleNamespace(name='Field notes')),
                            text=f'Sample {number} describes a seed tray.')
            for number in range(1, count + 1)]


class WorkspaceAnswerTests(SimpleTestCase):
    def test_staged_plan_keeps_independent_requests_and_only_earlier_dependencies(self):
        rows = [{'title': name, 'question': f'Find the {name} date', 'intent': 'retrieve'}
                for name in ('sowing', 'sprouting', 'transplant', 'harvest')]
        rows.append({'title': 'Compare', 'question': 'Compare sowing and harvest',
                     'intent': 'retrieve', 'depends_on': [4, 1, 4]})
        original = '. '.join(row['question'] for row in rows)
        plan, receipt = workspace_plan.choose_structured_plan(
            json.dumps({'tasks': rows}), original, has_history=False, staged=True)
        self.assertEqual(receipt['accepted_task_count'], 5)
        self.assertEqual(plan[-1]['depends_on'], [1, 4])
        rows[0]['depends_on'] = [2]
        _, rejected = workspace_plan.choose_structured_plan(
            json.dumps({'tasks': rows}), original, has_history=False, staged=True)
        self.assertEqual(rejected['fallback_reason'], 'invalid_plan')

    def test_only_the_current_request_supplies_verbatim_tool_arguments(self):
        tasks = [{'task_id': 1, 'question': 'Check tray A1'}, {'task_id': 2, 'question': 'Check tray B2'}]
        original = 'Check tray A1 and Check tray B2'
        self.assertEqual(workspace_delivery.stage_inputs(original, tasks, tasks[0]), ('Check tray A1',))
        tasks[1]['question'] = 'Check tray C3'
        self.assertEqual(workspace_delivery.stage_inputs(original, tasks, tasks[1]), ())
        replacement = {**tasks[0], 'resume_action': 'replace'}
        self.assertEqual(workspace_delivery.stage_inputs(
            original, tasks, replacement, supplement='Check tray D4'), ('Check tray D4',))

    def test_pending_search_requires_a_verbatim_hint_from_the_completed_lookup(self):
        original = 'Find the variety and check its seedling period'
        tasks = [{'task_id': 1, 'intent': 'retrieve', 'question': 'Find the variety'},
                 {'task_id': 2, 'intent': 'retrieve', 'question': 'check its seedling period'}]
        proposal = {'action': 'refine', 'source': 1, 'target': 2, 'quote': 'T-14', 'goal': ''}

        def decide(excerpts):
            return workspace_delivery.next_step(json.dumps(proposal), original, tasks, {1}, excerpts,
                                                current_id=1, allow_lookup=True)

        self.assertEqual(decide({1: ['T-', '14']}).action, 'unresolved')
        change = decide({1: ['The spring plan selects T-14.']})
        self.assertEqual(change.action, 'adjust')
        change.apply(tasks)
        self.assertEqual(tasks[1]['query_hint'], 'T-14')
        self.assertEqual(tasks[1]['followup_of'], 1)
        self.assertNotIn('query_hint', workspace_plan.public_task(tasks[1]))

    def test_followup_keeps_source_scope_and_cannot_repeat_or_invent_a_goal(self):
        original = 'Find the variety and check its seedling period'
        tasks = [{'task_id': 1, 'intent': 'retrieve', 'question': 'Find the variety',
                  'document_version_ids': [7]}]
        proposal = {'action': 'lookup', 'target': 1, 'source': 1, 'quote': 'T-14',
                    'goal': 'check its seedling period'}

        def decide(goal, allowed=True):
            return workspace_delivery.next_step(
                json.dumps({**proposal, 'goal': goal}), original, tasks, set(range(1, len(tasks) + 1)),
                {1: ['Selected variety T-14']}, current_id=len(tasks), allow_lookup=allowed)

        self.assertEqual(decide('find a supplier').action, 'unresolved')
        self.assertEqual(decide(proposal['goal'], False).action, 'unresolved')
        change = decide(proposal['goal'])
        self.assertEqual(change.action, 'add')
        change.apply(tasks)
        self.assertEqual(tasks[1]['document_version_ids'], [7])
        self.assertEqual(decide(proposal['goal']).action, 'unresolved')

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


class WorkspaceSourceTests(SimpleTestCase):
    def test_explicit_files_share_a_budget_without_expanding_the_allowed_scope(self):
        def row(pk, version, text):
            return SimpleNamespace(pk=pk, version_id=version, text=text)

        first = [row(1, 7, 'Basil'), row(2, 7, 'Mint')]
        extra = [row(3, 9, 'Sage')]
        self.assertEqual(missing_versions([], [7]), [])
        self.assertEqual(missing_versions([7, 9, 9], [7]), [9])
        result = merge_document_sources(first, extra, required_versions=[7, 9], limit=2)
        self.assertEqual(result, [first[0], extra[0]])
        for bad in (row(4, 11, 'Thyme'), row(1, 7, 'Changed text')):
            with self.assertRaises(PermissionError):
                merge_document_sources(first, [bad], required_versions=[7, 9], limit=2)

    def test_followup_requires_current_words_and_separate_approval(self):
        question = 'Compare basil and sage.'
        first = {'status': 'not_found'}
        self.assertEqual(public_alternative('sage', question), 'sage')
        self.assertEqual(public_alternative('sage', 'message'), '')
        self.assertEqual(public_alternative('thyme', question), '')
        with (patch.object(web_search_agent, 'web_search_enabled', return_value=True) as enabled,
              patch.object(web_search_agent, 'run_web_search') as search):
            def follow(candidate, decision):
                return web_search_agent.complete_public_followup(
                    question, 'basil', candidate, first, decision, running=lambda: True)

            self.assertEqual(follow('thyme', '{"approved":true}'), first)
            self.assertEqual(follow('sage', '{"approved":false}'), first)
            self.assertEqual(follow('sage', '{"approved":true,"query":"thyme"}'), first)
            enabled.return_value = False
            self.assertEqual(follow('sage', '{"approved":true}'), {'status': 'unavailable'})
            search.assert_not_called()
            enabled.return_value = True
            search.return_value = {'status': 'ok', 'data': [
                {'title': 'Sage', 'snippet': 'Growing sage in a container', 'url': 'https://example.org/sage'}]}
            self.assertEqual(follow('sage', '{"approved":true}')['status'], 'ok')
            search.assert_called_once()
            self.assertEqual(search.call_args.args, ('sage',))

    def test_duplicates_cannot_crowd_out_another_topic(self):
        rows = [
            {'title': 'Basil', 'snippet': 'Short', 'url': 'https://example.org/herbs#intro'},
            {'title': 'Basil', 'snippet': 'Growing basil from seed in spring',
             'url': 'https://example.org/herbs#spring'},
            {'title': 'Sage', 'snippet': 'Caring for sage all year', 'url': 'https://example.org/sage'},
        ]
        hits = rank_web_results(rows, query='basil', alternative='sage', max_results=2)
        self.assertCountEqual(hits, rows[1:])

    def test_only_actual_results_survive_split_link_frames(self):
        valid = 'https://example.org/sage'
        stream = WebLinkStream([valid])
        emitted = stream.feed(valid + ' ' + valid)
        self.assertEqual(emitted, valid + ' ')
        self.assertEqual(stream.feed('/other', final=True), '（网址未核实）')

    def test_only_visible_prose_survives_chunk_boundaries(self):
        parts = ['[[草', '稿]]draft[[答', '复]]Water ', '<thi', 'nk>notes</think>', 'daily.']
        stream = AnswerVisibility()
        visible = ''.join(stream.feed(part) for part in parts) + stream.finish()
        self.assertEqual(visible, 'Water daily.')
        self.assertEqual(visible, strip_private_blocks(''.join(parts)))
        self.assertEqual(strip_private_blocks('Done.<analysis>unfinished'), 'Done.')

    def test_arithmetic_uses_attached_values_and_consistent_units(self):
        excerpts = ['Tray A holds 8 kg.', 'Tray B holds 5 kg.']
        self.assertEqual(verified_claim('<calc>8+5</calc> kg', excerpts), '8+5 = 13 kg')
        self.assertIsNone(verified_claim('<calc>8+6</calc> kg', excerpts))
        self.assertIsNone(verified_claim('<calc>8+5</calc> g', excerpts))
        self.assertIsNone(verified_claim('13 kg', excerpts))
