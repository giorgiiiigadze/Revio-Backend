from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Event
from unittest.mock import patch

from django.core.cache import cache
from django.db import close_old_connections
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from users.models import User


class TokenConcurrencyTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('token-race@example.com')
        self.token = RefreshToken.for_user(self.user)

    def request(self, name, logout=False):
        close_old_connections()
        try:
            client = APIClient()
            if logout:
                client.credentials(HTTP_AUTHORIZATION=f'Bearer {self.token.access_token}')
            return client.post(reverse(name), {'refresh': str(self.token)}).status_code
        finally:
            close_old_connections()

    def race(self, first_name, second_name, first_logout=False):
        entered, release, second_started = Event(), Event(), Event()
        original = RefreshToken.blacklist

        def paused_blacklist(token):
            if not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('Timed out waiting for test worker')
            return original(token)

        def second_request():
            second_started.set()
            return self.request(second_name)

        with patch.object(RefreshToken, 'blacklist', paused_blacklist), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.request, first_name, first_logout)
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(second_request)
                self.assertTrue(second_started.wait(5))
                # A second request must wait for the first revocation to commit.
                with self.assertRaises(TimeoutError):
                    second.result(timeout=0.2)
            finally:
                release.set()
            return first.result(timeout=5), second.result(timeout=5)

    def test_refresh_token_can_only_rotate_once_concurrently(self):
        self.assertEqual(self.race('token-refresh', 'token-refresh'), (200, 401))

    def test_logout_cannot_race_with_refresh(self):
        self.assertEqual(self.race('logout', 'token-refresh', first_logout=True), (204, 401))
