import tempfile
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from ai.tests.test_pipeline import output
from exercises.tests.helpers import generated
from sources.models import SourceMaterial
from users.models import User


class SourceReviewFixTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('source-review@example.com')
        self.client.force_authenticate(self.user)
        self.generate = patch('ai.services.source_processing.llm.generate', return_value=output()).start()
        patch('ai.services.llm.generate_exercises', side_effect=generated).start()
        self.addCleanup(patch.stopall)

    def new_source(self, **fields):
        return SourceMaterial.objects.create(user=self.user, source_type='text',
                                             raw_text='Gradient descent minimizes loss.', **fields)

    def busy_source(self):
        return self.new_source(knowledge_generated=True, status='processing', exercise_status='processing',
                               exercise_token=uuid4(), exercise_started_at=timezone.now())

    def process(self, source):
        return self.client.post(f'/api/sources/{source.pk}/process/')

    def test_conflict_with_another_source_leaves_source_retryable(self):
        busy, source = self.busy_source(), self.new_source()
        self.assertEqual(self.process(source).status_code, 409)
        source.refresh_from_db()
        self.assertEqual((source.status, source.exercise_status), ('failed', 'failed'))
        self.assertTrue(source.knowledge_generated)
        busy.refresh_from_db()
        self.assertEqual(busy.status, 'processing')

        SourceMaterial.objects.filter(pk=busy.pk).update(exercise_status='completed', exercise_token=None)
        self.assertEqual(self.process(source).status_code, 200)
        source.refresh_from_db()
        self.assertEqual(source.status, 'completed')
        self.assertEqual(self.generate.call_count, 1)

    def test_conflict_does_not_fail_a_running_attempt_on_the_same_source(self):
        source = self.busy_source()
        self.assertEqual(self.process(source).status_code, 409)
        source.refresh_from_db()
        self.assertEqual((source.status, source.exercise_status), ('processing', 'processing'))

    def test_second_knowledge_request_renews_the_lease(self):
        source = self.new_source()

        def respond(*args):
            if self.generate.call_count == 1:
                SourceMaterial.objects.filter(pk=source.pk).update(
                    processing_started_at=timezone.now() - timedelta(seconds=599))
                return {'title': 'Empty', 'subjects': []}
            source.refresh_from_db()
            self.assertGreater(source.processing_started_at, timezone.now() - timedelta(seconds=60))
            return output()

        self.generate.side_effect = respond
        self.assertEqual(self.process(source).status_code, 200)

    def test_superseded_attempt_does_not_make_a_second_request(self):
        source = self.new_source()

        def respond(*args):
            SourceMaterial.objects.filter(pk=source.pk).update(processing_token=uuid4())
            return {'title': 'Empty', 'subjects': []}

        self.generate.side_effect = respond
        self.assertEqual(self.process(source).status_code, 409)
        self.assertEqual(self.generate.call_count, 1)

    def test_storage_failure_after_delete_still_returns_204(self):
        with tempfile.TemporaryDirectory() as root, override_settings(PRIVATE_SOURCE_ROOT=root):
            created = self.client.post('/api/sources/', {
                'source_type': 'pdf', 'file': SimpleUploadedFile('a.pdf', b'%PDF-1.4 test %%EOF')})
            self.assertEqual(created.status_code, 201)
            with (patch('sources.storage.PrivateSourceStorage.delete', side_effect=PermissionError) as delete,
                  self.assertLogs('django', 'ERROR'), self.captureOnCommitCallbacks(execute=True)):
                response = self.client.delete(f"/api/sources/{created.data['id']}/")
            delete.assert_called_once()
        self.assertEqual(response.status_code, 204)
        self.assertFalse(SourceMaterial.objects.exists())
