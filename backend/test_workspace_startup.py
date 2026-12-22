"""Exercise the web client's first-run requests against a migrated test database."""

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import call, patch

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from conversation.models import Conversation
from model_gateway import configuration, dependencies, embeddings
from model_gateway.models import ModelAvailability, ModelBinding, ModelConfiguration


@override_settings(
    MCP_RAG_WORKSPACE_GROUPS_ENABLED=True,
    MCP_RAG_MFA_ENCRYPTION_KEY=Fernet.generate_key().decode('ascii'),
)
class WorkspaceStartupTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.credentials = {
            'username': 'owner-' + secrets.token_hex(6),
            'password': secrets.token_urlsafe(32),
        }
        self.setup_body = {**self.credentials, 'confirm_password': self.credentials['password']}
        self.assertEqual(self.client.get('/api/identity/csrf/').status_code, 200)

    def post(self, path, payload):
        return self.client.post(
            path, payload, content_type='application/json',
            HTTP_X_CSRFTOKEN=self.client.cookies['csrftoken'].value,
        )

    def install(self):
        self.assertEqual(self.client.get('/api/installation/status/').json(), {'status': 'uninitialized'})
        response = self.post('/api/installation/initialize/', self.setup_body)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), {'status': 'initialized'})

    def login(self):
        response = self.post('/api/identity/login/', self.credentials)
        self.assertEqual(response.status_code, 200)
        identity = response.json()
        self.assertEqual(identity['username'], self.credentials['username'])
        self.assertEqual(identity['role'], 'admin')
        self.assertEqual(identity['conversation_mode'], 'auto')
        self.assertEqual(self.client.get('/api/identity/me/').json(), identity)
        return identity['id']

    def test_only_one_admin_can_be_initialized_and_csrf_is_required(self):
        path = '/api/installation/initialize/'
        refused = self.client.post(path, self.setup_body, content_type='application/json')
        self.assertEqual(refused.status_code, 403)
        self.install()
        self.assertEqual(self.client.get('/api/installation/status/').json(), {'status': 'initialized'})
        other = {**self.setup_body, 'username': 'other-' + secrets.token_hex(6)}
        self.assertEqual(self.post(path, other).status_code, 409)
        self.assertFalse(get_user_model().objects.filter(username=other['username']).exists())

    def test_session_boundaries_and_csrf_rotation(self):
        self.install()
        sidebar = '/api/conversation/history/?view=sidebar'
        self.assertEqual(self.client.get('/api/identity/me/').status_code, 401)
        self.assertEqual(self.client.get(sidebar).status_code, 401)
        refused = self.client.post('/api/identity/login/', self.credentials, content_type='application/json')
        self.assertEqual(refused.status_code, 403)
        stale = self.client.cookies['csrftoken'].value
        self.login()
        self.assertEqual(self.client.get(sidebar).status_code, 200)
        logout = '/api/identity/logout/'
        self.assertEqual(self.client.post(logout, HTTP_X_CSRFTOKEN=stale).status_code, 403)
        self.assertEqual(self.client.get('/api/identity/me/').status_code, 200)
        self.assertEqual(self.post(logout, {}).status_code, 204)
        self.assertEqual(self.client.get(sidebar).status_code, 401)

    def test_new_workspace_has_no_content_and_exposes_upload_limits(self):
        self.install()
        owner_id = self.login()
        sidebar = self.client.get('/api/conversation/history/?view=sidebar')
        self.assertEqual(sidebar.json(), {'results': [], 'next_cursor': None})
        self.assertIn('no-store', sidebar.headers['Cache-Control'])
        files = self.client.get('/api/documents/?view=visible').json()
        self.assertEqual(files['results'], [])
        self.assertFalse(files['has_next'])
        graph = self.client.get('/api/knowledge-graph/')
        if settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
            self.assertEqual(graph.json()['nodes'], [])
            self.assertEqual(graph.json()['edges'], [])
        else:
            self.assertEqual(graph.status_code, 404)
            self.assertEqual(self.client.get('/api/management/graph-sync/').status_code, 404)
        policy = self.client.get('/api/documents/upload-policy/', HTTP_X_UPLOAD_OWNER=str(owner_id)).json()
        self.assertEqual(policy['upload_scope'], 'automatic')
        self.assertTrue(policy['can_upload'])
        self.assertIsNone(policy['reason_code'])
        self.assertGreater(policy['max_file_bytes'], 0)
        self.assertIn('.pdf', policy['allowed_extensions'])

    def test_admin_cannot_read_another_users_conversation(self):
        self.install()
        owner_id = self.login()
        own = Conversation.objects.create(owner_id=owner_id)
        other = get_user_model().objects.create_user(username='member-' + secrets.token_hex(6))
        private = Conversation.objects.create(owner=other)
        history = '/api/conversation/history/'
        sidebar = self.client.get(history + '?view=sidebar')
        self.assertEqual([entry['id'] for entry in sidebar.json()['results']], [own.pk])
        self.assertEqual(self.client.get(f'{history}{own.pk}/').json()['id'], own.pk)
        self.assertEqual(self.client.get(f'{history}{private.pk}/').status_code, 404)

    def _embedding_inventory(self):
        self.install()
        url = '/api/model-configurations/?purpose=embedding'
        self.assertIn(self.client.get(url).status_code, (401, 403))
        owner_id = self.login()
        with patch('model_gateway.configuration.current_administrator', return_value=None):
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.get('/api/model-configurations/').status_code, 403)
        contract = secrets.token_hex(32)
        registration = secrets.token_hex(32)
        self.enterContext(patch.object(configuration, 'EMBEDDING_GEMMA_GPU_CONTRACT', contract))
        self.enterContext(patch.object(configuration, 'EMBEDDING_GEMMA_REGISTERED_CONTRACTS', (registration,)))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected model probe')))
        empty = self.client.get(url).json()
        self.assertTrue(empty['registered_models'])
        self.assertEqual(empty['effective_embedding'], {'status': 'unconfigured', 'managed': False, 'label': None})
        self.assertNotIn('effective_embedding', self.client.get('/api/model-configurations/').json())

        def profile(name, **fields):
            return ModelConfiguration.objects.create(
                created_by_id=owner_id, label=name, purpose='embedding',
                configuration={'label': name, 'purpose': 'embedding', 'model': name,
                               'endpoint': f'https://{name}.example.invalid', **fields})

        reader = profile('editable')
        ModelBinding.objects.create(purpose='embedding', profile=reader, revision=1)
        self.assertEqual(self.client.get(url).json()['effective_embedding'],
                         {'status': 'configured', 'managed': False, 'label': reader.label})
        self.assertEqual([row['id'] for row in self.client.get(url).json()['results']], [reader.pk])
        probe = {'purpose': 'embedding', 'use_current': True}
        with patch.object(embeddings, 'embedding_client_from_configuration') as client:
            response = self.post('/api/model-configurations/test/', probe)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {'code': 'embedding_changed'})
            client.assert_not_called()
        writer = profile('writer', provider='sentence_transformers', contract_sha256=contract, quantization='bf16')
        ModelBinding.objects.create(purpose='embedding_write', profile=writer, revision=1)
        unavailable = {'status': 'unavailable', 'managed': True, 'label': None}
        self.assertEqual(self.client.get(url).json()['effective_embedding'], unavailable)
        configuration._open_verified_profile(writer, embedding_write=True)
        return reader, writer

    def test_embedding_inventory_separates_the_effective_writer_from_editable_models(self):
        reader, writer = self._embedding_inventory()
        url = '/api/model-configurations/?purpose=embedding'
        data = self.client.get(url).json()
        self.assertEqual(data['effective_embedding'], {'status': 'configured', 'managed': True, 'label': writer.label})
        self.assertEqual(data['current']['profile_id'], reader.pk)
        self.assertEqual(data['results'], [])
        self.assertEqual(data['availability'], [])
        self.assertEqual(data['registered_models'], [])
        for private in ('embedding_write', 'secret_ref', 'dependency_digest',
                        writer.configuration['endpoint'], writer.configuration['contract_sha256']):
            self.assertNotIn(private, repr(data))
        readiness = self.client.get('/api/management/readiness/').json()['checks']
        check = next(item for item in readiness if item['code'] == 'embedding_model')
        self.assertTrue(check['configured'])
        self.assertIn(writer.label, check['message'])
        ModelAvailability.objects.filter(profile=writer).update(is_open=False)
        unavailable = {'status': 'unavailable', 'managed': True, 'label': None}
        self.assertEqual(self.client.get(url).json()['effective_embedding'], unavailable)
        with patch.object(configuration, 'EMBEDDING_GEMMA_GPU_CONTRACT', ''):
            data = self.client.get(url).json()
            self.assertEqual(data['effective_embedding'], unavailable)
            self.assertEqual(data['results'], [])

    def test_managed_embedding_rejects_old_actions_without_reusing_credentials(self):
        reader, writer = self._embedding_inventory()
        base = '/api/model-configurations/'
        previous = {'purpose': 'embedding', 'endpoint': reader.configuration['endpoint'],
                    'profile_id': reader.pk, 'model': reader.configuration['model'], 'api_key': ''}
        with patch('model_gateway.views.probe_models') as catalog, \
                patch.object(embeddings, 'embedding_client_from_configuration') as client:
            for path, body in [('', previous), ('test/', previous),
                               (f'{reader.pk}/activate/', {'expected_revision': 1}),
                               (f'{reader.pk}/disable/', {'expected_revision': 1})]:
                response = self.post(base + path, body)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json(), {'code': 'embedding_managed'})
            catalog.assert_not_called()
            client.assert_not_called()
        self.assertEqual(dependencies.embedding_write_snapshot()['profile_id'], writer.pk)
        self.assertEqual(ModelConfiguration.objects.count(), 2)

    def test_managed_probe_uses_only_fixed_inputs_and_keeps_bindings(self):
        reader, writer = self._embedding_inventory()
        url = '/api/model-configurations/test/'
        payload = {'purpose': 'embedding', 'use_current': True}
        before = list(ModelBinding.objects.order_by('pk').values())
        with patch.object(embeddings, 'embedding_client_from_configuration') as client:
            for extra in ({'profile_id': reader.pk}, {'endpoint': reader.configuration['endpoint']},
                          {'api_key': ''}, {'use_current': 1}, {'purpose': 'chat'}, {'model': reader.label},
                          {'input': 'untrusted'}, {'use_current': False}):
                self.assertEqual(self.post(url, {**payload, **extra}).status_code, 400)
            with patch('model_gateway.configuration.current_administrator', return_value=None):
                self.assertEqual(self.post(url, payload).status_code, 403)
            client.assert_not_called()
            response = self.post(url, payload)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {'source': 'current_embedding', 'label': writer.label})
            client.assert_called_once_with(dependencies.embedding_write_snapshot())
            self.assertEqual(client.return_value.call_args_list, [
                call(embeddings.EMBEDDING_PROBE_TEXT, input_type='query'),
                call(embeddings.EMBEDDING_PROBE_TEXT, input_type='document'),
            ])
        self.assertEqual(list(ModelBinding.objects.order_by('pk').values()), before)

    def test_managed_probe_stops_on_changes_and_sanitizes_failures(self):
        _, writer = self._embedding_inventory()
        url = '/api/model-configurations/test/'
        payload = {'purpose': 'embedding', 'use_current': True}
        with patch.object(embeddings, 'embedding_client_from_configuration') as client:
            client.return_value.side_effect = [None, RuntimeError('synthetic upstream detail')]
            response = self.post(url, payload)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {'code': 'embedding_unavailable'})
            client.return_value.reset_mock()
            client.return_value.side_effect = lambda *a, **kw: ModelAvailability.objects.filter(
                profile=writer).update(is_open=False)
            response = self.post(url, payload)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {'code': 'embedding_changed'})
            self.assertEqual(client.return_value.call_count, 1)
            client.reset_mock()
            self.assertEqual(self.post(url, payload).status_code, 409)
            client.assert_not_called()

    def test_managed_probe_rechecks_permissions_between_requests(self):
        _, writer = self._embedding_inventory()
        with patch.object(embeddings, 'embedding_client_from_configuration') as client:
            client.return_value.side_effect = lambda *a, **kw: get_user_model().objects.filter(
                pk=writer.created_by_id).update(is_active=False)
            response = self.post('/api/model-configurations/test/', {'purpose': 'embedding', 'use_current': True})
            self.assertEqual(response.status_code, 403)
            self.assertEqual(client.return_value.call_count, 1)

    @override_settings(MCP_RAG_MODEL_ENDPOINT='', MCP_RAG_MODEL_NAME='', MCP_RAG_MODEL_ALLOWED_PUBLIC_ORIGINS=())
    def test_setup_is_offline_then_only_contacts_the_configured_provider(self):
        url = '/api/model-configurations/'
        with patch('socket.socket.connect', side_effect=AssertionError('Unexpected outbound connection')) as connect:
            self.install()
            self.login()
            purposes = {'chat', 'classification', 'embedding', 'rerank'}
            if settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
                purposes.add('graph')
            else:
                self.assertEqual(self.client.get(url, {'purpose': 'graph'}).status_code, 400)
            for purpose in sorted(purposes):
                catalog = self.client.get(url, {'purpose': purpose}).json()
                self.assertEqual(set(catalog['activation_purposes']), purposes)
                self.assertFalse(catalog['current'].get('endpoint'))
                self.assertEqual(catalog['results'], [])
            refused = self.post(url + 'test/', {'endpoint': 'https://unlisted.invalid/v1', 'api_key': ''})
            self.assertEqual(refused.status_code, 400)
            connect.assert_not_called()

        key = secrets.token_urlsafe(32)
        requests = []

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, content_type, data):
                requests.append((self.path, self.headers.get('Authorization') == 'Bearer ' + key))
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.reply('application/json', b'{"data":[{"id":"local-chat"}]}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if body['model'] != 'local-chat' or body['stream'] is not True:
                    self.send_error(400)
                    return
                self.reply('text/event-stream', (
                    b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
                    b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'))

        with ThreadingHTTPServer(('127.0.0.1', 0), Provider) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                endpoint = f'http://127.0.0.1:{server.server_port}/v1'
                response = self.post(url, {'endpoint': endpoint, 'api_key': key, 'expected_revision': 0})
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()['model'], 'local-chat')
                self.assertEqual(response.json()['cancellation'], 'closed')
                self.assertNotIn(key.encode(), response.content)
                self.assertNotIn(key.encode(), self.client.get(url).content)
                profile = ModelConfiguration.objects.get(pk=response.json()['profile_id'])
                self.assertNotIn(key.encode(), bytes(profile.encrypted_api_key))
                self.assertNotIn(key, json.dumps(profile.configuration))
                self.assertEqual(requests, [('/v1/models', True), ('/v1/chat/completions', True),
                                            ('/v1/chat/completions', True)])
            finally:
                server.shutdown()
                worker.join(2)
