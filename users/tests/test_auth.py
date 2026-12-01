from datetime import timedelta

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from users.models import User

PASSWORD = "Tidal!Orbit#4829"


class AuthenticationTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("person@example.com", PASSWORD)

    def login(self, **overrides):
        return self.client.post(reverse("login"), {"email": self.user.email, "password": PASSWORD, **overrides})

    def authenticate(self, user=None):
        token = RefreshToken.for_user(user or self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
        return token

    def test_register_hashes_password_and_returns_only_public_fields(self):
        response = self.client.post(reverse("register"), {
            "email": " NEW@Example.COM ", "password": PASSWORD,
            "first_name": "New", "is_staff": True, "is_superuser": True,
        })
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(email="new@example.com")
        self.assertTrue(user.check_password(PASSWORD))
        self.assertNotEqual(user.password, PASSWORD)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(set(response.data), {"id", "email", "first_name", "last_name", "date_joined"})

    def test_register_rejects_duplicate_email_case_insensitively(self):
        response = self.client.post(reverse("register"), {"email": "PERSON@EXAMPLE.COM", "password": PASSWORD})
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data)

    def test_register_validates_email_and_password(self):
        for payload in ({}, {"email": "invalid", "password": PASSWORD},
                        {"email": "new@example.com", "password": "12345678"},
                        {"email": "new@example.com", "password": "a"},
                        {"email": "new@example.com", "password": "x" * 129},
                        {"email": "person2@example.com", "password": "person2@example.com"}):
            with self.subTest(payload=payload):
                cache.clear()
                self.assertEqual(self.client.post(reverse("register"), payload).status_code, 400)

    def test_login_returns_access_and_refresh_with_normalized_email(self):
        response = self.login(email="PERSON@EXAMPLE.COM")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.data), {"access", "refresh"})
        self.assertEqual(str(AccessToken(response.data["access"])["user_id"]), str(self.user.pk))

    def test_login_rejects_bad_credentials_and_inactive_user(self):
        for overrides in ({"password": "wrong"}, {"email": "missing@example.com"}):
            self.assertEqual(self.login(**overrides).status_code, 401)
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.client.post(reverse("login"), {}).status_code, 400)

    def test_refresh_rotates_and_blacklists_previous_token(self):
        original = self.login().data["refresh"]
        response = self.client.post(reverse("token-refresh"), {"refresh": original})
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.data["refresh"], original)
        self.assertIn("access", response.data)
        self.assertEqual(self.client.post(reverse("token-refresh"), {"refresh": original}).status_code, 401)
        self.assertEqual(self.client.post(reverse("token-refresh"), {"refresh": response.data["refresh"]}).status_code, 200)

    def test_refresh_rejects_missing_malformed_expired_and_access_tokens(self):
        expired = RefreshToken.for_user(self.user)
        expired.set_exp(lifetime=timedelta(seconds=-1))
        for token in ("bad", str(expired), str(AccessToken.for_user(self.user))):
            self.assertEqual(self.client.post(reverse("token-refresh"), {"refresh": token}).status_code, 401)
        self.assertEqual(self.client.post(reverse("token-refresh"), {}).status_code, 400)

    def test_refresh_rejects_inactive_and_deleted_users(self):
        refresh = str(RefreshToken.for_user(self.user))
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.client.post(reverse("token-refresh"), {"refresh": refresh}).status_code, 401)
        self.user.delete()
        self.assertEqual(self.client.post(reverse("token-refresh"), {"refresh": refresh}).status_code, 401)

    def test_logout_blacklists_refresh(self):
        refresh = self.authenticate()
        response = self.client.post(reverse("logout"), {"refresh": str(refresh)})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.client.post(reverse("token-refresh"), {"refresh": str(refresh)}).status_code, 401)
        self.assertEqual(self.client.post(reverse("logout"), {"refresh": str(refresh)}).status_code, 400)
        # Access tokens retain their short lifetime after logout.
        self.assertEqual(self.client.get(reverse("me")).status_code, 200)

    def test_logout_requires_auth_and_own_valid_refresh(self):
        self.assertEqual(self.client.post(reverse("logout"), {}).status_code, 401)
        self.authenticate()
        other = User.objects.create_user("other@example.com", PASSWORD)
        for payload in ({}, {"refresh": "bad"}, {"refresh": str(RefreshToken.for_user(other))}):
            self.assertEqual(self.client.post(reverse("logout"), payload).status_code, 400)

    def test_me_requires_valid_active_user(self):
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer invalid")
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)
        token = AccessToken.for_user(self.user)
        token.set_exp(lifetime=timedelta(seconds=-1))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)
        self.authenticate()
        response = self.client.get(reverse("me"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["email"], self.user.email)
        self.assertNotIn("password", response.data)
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.client.get(reverse("me")).status_code, 401)

    def test_authentication_endpoints_are_rate_limited(self):
        for name, count, payload, authenticated in (
            ("register", 5, {}, False), ("login", 10, {}, False),
            ("token-refresh", 30, {}, False), ("logout", 30, {}, True),
        ):
            with self.subTest(endpoint=name):
                cache.clear()
                self.client.credentials()
                if authenticated:
                    self.authenticate()
                for _ in range(count):
                    self.assertNotEqual(self.client.post(reverse(name), payload).status_code, 429)
                response = self.client.post(reverse(name), payload)
                self.assertEqual(response.status_code, 429)
                self.assertIn("Retry-After", response)


class UserModelTests(TestCase):
    def test_manager_and_superuser(self):
        user = User.objects.create_superuser("ADMIN@Example.com", PASSWORD)
        self.assertEqual(user.email, "admin@example.com")
        self.assertTrue(user.is_staff and user.is_superuser)
        with self.assertRaises(ValueError):
            User.objects.create_user("")
        with self.assertRaises(ValueError):
            User.objects.create_superuser("bad@example.com", PASSWORD, is_staff=False)

    def test_database_prevents_case_insensitive_duplicates(self):
        User.objects.create_user("person@example.com", PASSWORD)
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.bulk_create([User(email="PERSON@EXAMPLE.COM")])
