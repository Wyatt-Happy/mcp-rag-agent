"""Fresh installs must not depend on a pre-existing service, user or credential."""
import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from agent_runtime.gateway import ModelGateway
from config.celery import check_broker_environment
from config.local_keys import instance_keys
from ingestion.mineru_client import MineruClient
from model_gateway import configuration as profiles
from operations.deployment_bootstrap import ensure_mineru_policy


class SelfHostingTests(SimpleTestCase):
    def test_inherited_celery_urls_cannot_redirect_tasks(self):
        for name in ('CELERY_BROKER_URL', 'CELERY_BROKER_READ_URL', 'CELERY_BROKER_WRITE_URL',
                     'CELERY_RESULT_BACKEND'):
            with self.subTest(name=name), patch.dict(os.environ, {name: 'other-instance'}, clear=True):
                with self.assertRaisesRegex(ImproperlyConfigured, name) as caught:
                    check_broker_environment()
                self.assertNotIn('other-instance', str(caught.exception))

    @override_settings(MCP_RAG_MINERU_LOCAL_API_URL='', MCP_RAG_MINERU_ALLOWED_KB_IDS=(7,))
    def test_public_pdf_transport_requires_explicit_consent_even_with_a_key(self):
        facts = {'user_id': 1, 'receipt': SimpleNamespace(knowledge_base_id=7)}
        with patch.dict(os.environ, {'MCP_RAG_MINERU_API_KEY_FILE': os.devnull}, clear=True), \
                patch('reviews.models.EgressPolicy.objects.get_or_create') as allow:
            ensure_mineru_policy(facts)
            allow.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'mineru_not_configured'):
                MineruClient(token=secrets.token_hex(16))
            os.environ['MCP_RAG_MINERU_ALLOW_PUBLIC'] = '1'
            ensure_mineru_policy(facts)
            allow.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'mineru_not_configured'):
                MineruClient(token=secrets.token_hex(16))
            os.environ['MCP_RAG_MINERU_PUBLIC_API_URL'] = 'https://example.invalid/api/v4'
            with override_settings(MCP_RAG_MINERU_ALLOWED_KB_IDS=()):
                ensure_mineru_policy(facts)
                allow.assert_not_called()
            ensure_mineru_policy(facts)
            allow.assert_called_once()
            self.assertIsInstance(MineruClient(token=secrets.token_hex(16)), MineruClient)

    @override_settings(MCP_RAG_MINERU_LOCAL_API_URL='http://127.0.0.1:1', MCP_RAG_MINERU_ALLOWED_KB_IDS=(7,))
    def test_local_parser_does_not_need_public_consent(self):
        with patch.dict(os.environ, {'MCP_RAG_MINERU_LOCAL_API_KEY_FILE': os.devnull}, clear=True), \
                patch('reviews.models.EgressPolicy.objects.get_or_create') as allow:
            ensure_mineru_policy({'user_id': 1, 'receipt': SimpleNamespace(knowledge_base_id=7)})
            self.assertEqual(allow.call_args.kwargs['defaults']['credential_ref'],
                             'MCP_RAG_MINERU_LOCAL_API_KEY_FILE')

    @override_settings(MCP_RAG_WEB_SEARCH_URL='')
    def test_unconfigured_search_never_dispatches(self):
        from retrieval.web_search import WebSearchError, search_web
        with patch('retrieval.models.WebSearchPolicy.objects.filter') as records, \
                patch('retrieval.web_search.WebSearchAgent') as client:
            records.return_value.first.return_value.enabled = True
            with self.assertRaises(WebSearchError):
                search_web('public example')
            client.assert_not_called()

    @override_settings(MCP_RAG_WEB_READ_PAGES=True)
    def test_admin_can_stop_search_even_with_a_configured_endpoint(self):
        from retrieval.web_search import WebSearchError, search_web
        with (patch('retrieval.models.WebSearchPolicy.objects.filter') as records,
              patch('retrieval.web_search.web_search_configured', return_value=True),
              patch('retrieval.web_search.WebSearchAgent') as client):
            records.return_value.first.return_value.enabled = False
            with self.assertRaises(WebSearchError):
                search_web('public example')
            client.assert_not_called()

    def test_page_reading_requires_both_grants_even_with_a_cached_result(self):
        from agents import web_search_agent as bridge
        first = {'status': 'ok', 'data': [{'url': 'https://example.org/garden'}]}
        for reader, admin in ((False, True), (True, False)):
            with (self.subTest(reader=reader, admin=admin),
                  override_settings(MCP_RAG_WEB_READ_PAGES=reader),
                  patch.object(bridge, 'web_search_enabled', return_value=admin),
                  patch.object(bridge, 'read_batch') as fetch,
                  patch.object(bridge, 'run_web_search') as search,
                  patch.object(bridge, 'research') as research):
                stream = bridge.read_public_sources(
                    'Garden hours', 'Garden', first, running=lambda: True, decide=None,
                    allow_supplement=True, full_question='Garden hours', enabled=lambda: True)
                with self.assertRaises(StopIteration) as stopped:
                    next(stream)
                self.assertEqual(stopped.exception.value, {'status': 'cancelled'})
                research.return_value.send.assert_not_called()
                fetch.assert_not_called()
                search.assert_not_called()

    def test_no_preconfigured_embedding_service(self):
        with patch.object(profiles, 'EMBEDDING_GEMMA_REGISTERED_CONTRACTS', (), create=True):
            self.assertEqual(profiles.registered_embedding_models(), [])
            with self.assertRaises(ValueError):
                profiles._registered_embedding_configuration('http://localhost', 'unknown')

    def test_model_endpoints_are_opt_in(self):
        with patch.dict(os.environ, {}, clear=True), patch('socket.socket.connect') as connect:
            with self.assertRaisesRegex(ValueError, 'mineru_not_configured'):
                MineruClient()
            with self.assertRaises((KeyError, ValueError)):
                ModelGateway.from_env()
            connect.assert_not_called()

    def test_operator_can_register_their_own_embedding_contract(self):
        contract = secrets.token_hex(32)
        with patch.object(profiles, 'EMBEDDING_GEMMA_REGISTERED_CONTRACTS', (contract,)):
            self.assertEqual(profiles.registered_embedding_models()[0]['models'], ['eg2-' + contract])

    def test_keys_are_independent_and_survive_a_restart(self):
        with TemporaryDirectory() as first, TemporaryDirectory() as second:
            keys = instance_keys(Path(first))
            self.assertGreaterEqual(len(keys['django']), 50)
            self.assertEqual(keys, instance_keys(Path(first)))
            other = instance_keys(Path(second))
            self.assertNotEqual(keys['django'], other['django'])
            self.assertNotEqual(keys['mfa'], other['mfa'])

    def test_missing_or_invalid_keys_are_never_silently_replaced(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'local.sqlite3').touch()
            with self.assertRaises(ImproperlyConfigured):
                instance_keys(root)
            path = root / 'instance.key'
            self.assertFalse(path.exists())
            path.write_text('{}')
            with self.assertRaises(ImproperlyConfigured):
                instance_keys(root)
            self.assertEqual(path.read_text(), '{}')
