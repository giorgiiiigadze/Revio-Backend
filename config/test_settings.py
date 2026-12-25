import json
import os
import subprocess
import sys

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APITestCase

from users.models import User


def load_settings(**overrides):
    """Import settings in a fresh process, as a production worker would."""
    env = {**os.environ, 'DJANGO_DEBUG': 'False', 'REDIS_URL': 'redis://127.0.0.1:6379/0', **overrides}
    script = ('import json; from config import settings as s; '
              'print(json.dumps([s.REST_FRAMEWORK["NUM_PROXIES"], getattr(s, "SECURE_PROXY_SSL_HEADER", None)]))')
    return subprocess.run([sys.executable, '-c', script], env=env, cwd=settings.BASE_DIR, capture_output=True, text=True)


class ProxySettingsTests(SimpleTestCase):
    def test_proxy_settings_come_from_environment(self):
        result = load_settings(NUM_PROXIES='2', TRUST_X_FORWARDED_PROTO='True')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [2, ['HTTP_X_FORWARDED_PROTO', 'https']])

    def test_forwarded_headers_are_untrusted_by_default(self):
        result = load_settings(NUM_PROXIES='0', TRUST_X_FORWARDED_PROTO='False')
        self.assertEqual(json.loads(result.stdout), [0, None])

    def test_negative_proxy_count_is_rejected(self):
        self.assertIn('NUM_PROXIES must be', load_settings(NUM_PROXIES='-1').stderr)


class ProxyBehaviorTests(APITestCase):
    def setUp(self):
        cache.clear()
        User.objects.create_user('proxy@example.com', 'S3cure-pass-x')

    def login(self, address, password):
        return self.client.post('/api/auth/login/', {'email': 'proxy@example.com', 'password': password},
                                format='json', HTTP_X_FORWARDED_FOR=address)

    def test_login_limit_is_per_client_behind_a_trusted_proxy(self):
        with override_settings(REST_FRAMEWORK={**settings.REST_FRAMEWORK, 'NUM_PROXIES': 1}):
            for _ in range(10):
                self.login('192.0.2.1', 'wrong')
            self.assertEqual(self.login('192.0.2.1', 'S3cure-pass-x').status_code, 429)
            self.assertEqual(self.login('192.0.2.2', 'S3cure-pass-x').status_code, 200)

    @override_settings(SECURE_SSL_REDIRECT=True, SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'))
    def test_forwarded_https_request_is_not_redirected(self):
        self.assertEqual(self.client.get('/api/auth/me/', HTTP_X_FORWARDED_PROTO='https').status_code, 401)
        self.assertEqual(self.client.get('/api/auth/me/').status_code, 301)


class NestedJSONTests(APITestCase):
    def test_deeply_nested_json_returns_400(self):
        cache.clear()
        for body in ('[' * 200000, '{"a":' * 200000):
            response = self.client.post('/api/auth/login/', body, content_type='application/json')
            self.assertEqual(response.status_code, 400)
