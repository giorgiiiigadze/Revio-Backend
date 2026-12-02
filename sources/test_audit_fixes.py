from pathlib import Path
import tempfile
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.db import close_old_connections
from django.core.cache import cache
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle
from sources.models import SourceMaterial
from sources.tests import pdf, PDF
from users.models import User

class QuotaTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('quota@example.com')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = override_settings(PRIVATE_SOURCE_ROOT=Path(self.directory.name))
        self.settings.enable(); self.addCleanup(self.settings.disable)

    @override_settings(SOURCE_USER_MAX_BYTES=5)
    def test_byte_limit_delete_releases_capacity(self):
        payload = {'source_type': 'text', 'raw_text': '12345'}
        created = self.client.post('/api/sources/', payload)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.client.post('/api/sources/', payload).status_code, 413)
        self.client.delete(f'/api/sources/{created.data["id"]}/')
        self.assertEqual(self.client.post('/api/sources/', payload).status_code, 201)

    @override_settings(SOURCE_USER_MAX_COUNT=1)
    def test_count_limit_and_failed_file_insert_cleanup(self):
        with patch.object(SourceMaterial, 'save', side_effect=RuntimeError('insert failed')):
            with self.assertRaises(RuntimeError):
                self.client.post('/api/sources/', {'source_type': 'pdf', 'file': pdf()}, format='multipart')
        self.assertFalse(any(Path(self.directory.name).rglob('*.pdf')))
        self.assertEqual(SourceMaterial.objects.count(), 0)
        self.assertEqual(self.client.post('/api/sources/', {'source_type': 'text', 'raw_text': 'x'}).status_code, 201)
        self.assertEqual(self.client.post('/api/sources/', {'source_type': 'text', 'raw_text': 'x'}).status_code, 413)

    def test_creation_throttles_shared_between_clients(self):
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {'source_create': '1/hour'}):
            self.assertEqual(self.client.post('/api/sources/', {'source_type': 'text', 'raw_text': 'x'}).status_code, 201)
            other = APIClient(); other.force_authenticate(self.user)
            self.assertEqual(other.post('/api/sources/', {'source_type': 'text', 'raw_text': 'x'}).status_code, 429)

class ConcurrentQuotaTests(TransactionTestCase):
    @override_settings(SOURCE_USER_MAX_COUNT=1)
    def test_concurrent_creates_cannot_overrun_quota(self):
        cache.clear()
        user = User.objects.create_user('concurrent-quota@example.com')
        def create(_):
            close_old_connections()
            try:
                client = APIClient(); client.force_authenticate(User.objects.get(pk=user.pk))
                return client.post('/api/sources/', {'source_type': 'text', 'raw_text': 'x'}).status_code
            finally: close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(create, range(2))), [201, 413])
        self.assertEqual(SourceMaterial.objects.count(), 1)

    @override_settings(SOURCE_USER_MAX_BYTES=len(PDF), SOURCE_USER_MAX_COUNT=1000)
    def test_concurrent_uploads_cannot_overrun_byte_quota(self):
        cache.clear()
        user = User.objects.create_user('concurrent-files@example.com')
        def upload(_):
            close_old_connections()
            try:
                client = APIClient(); client.force_authenticate(User.objects.get(pk=user.pk))
                return client.post('/api/sources/', {'source_type': 'pdf', 'file': pdf()}, format='multipart').status_code
            finally: close_old_connections()
        with tempfile.TemporaryDirectory() as directory, override_settings(PRIVATE_SOURCE_ROOT=Path(directory)):
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(upload, range(2))), [201, 413])
            self.assertEqual(len(list(Path(directory).rglob('*.pdf'))), 1)
            source = SourceMaterial.objects.get(user=user)
            client = APIClient(); client.force_authenticate(user)
            self.assertEqual(client.delete(f'/api/sources/{source.pk}/').status_code, 204)
            self.assertFalse(list(Path(directory).rglob('*.pdf')))
