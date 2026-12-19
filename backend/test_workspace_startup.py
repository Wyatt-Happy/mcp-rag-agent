"""Exercise the web client's first-run requests against a migrated test database."""

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from conversation.models import Conversation
from model_gateway.models import ModelConfiguration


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
        graph = self.client.get('/api/knowledge-graph/').json()
        self.assertEqual(graph['nodes'], [])
        self.assertEqual(graph['edges'], [])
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

    @override_settings(MCP_RAG_MODEL_ENDPOINT='', MCP_RAG_MODEL_NAME='', MCP_RAG_MODEL_ALLOWED_PUBLIC_ORIGINS=())
    def test_setup_is_offline_then_only_contacts_the_configured_provider(self):
        url = '/api/model-configurations/'
        with patch('socket.socket.connect', side_effect=AssertionError('Unexpected outbound connection')) as connect:
            self.install()
            self.login()
            for purpose in ('chat', 'classification', 'embedding', 'rerank', 'graph'):
                catalog = self.client.get(url, {'purpose': purpose}).json()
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
