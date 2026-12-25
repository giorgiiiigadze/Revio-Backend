from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from ai.exceptions import GenerationError, ProcessingError, SOURCE_EVIDENCE_ERROR
from ai.schemas import GeneratedKnowledge
from ai.services.source_processing import process_source
from knowledge.models import Subject, Topic, Concept
from sources.models import SourceMaterial
from users.models import User


def output():
    return {'title': 'Optimization notes', 'subjects': [{
        'title': 'Machine Learning', 'category': 'computer_science',
        'description': 'Learning from data', 'existing_id': None,
        'topics': [{'title': 'Optimization', 'description': 'Minimizing loss', 'existing_id': None,
                    'concepts': [{'title': 'Gradient Descent', 'explanation': 'Updates parameters to reduce loss.',
                                  'existing_id': None, 'source_evidence': 'Gradient descent minimizes loss.'}]}]}]}


class PipelineTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('ai@example.com')
        self.other = User.objects.create_user('foreign@example.com')
        self.client.force_authenticate(self.user)
        self.source = self.new_source()
        self.url = f'/api/sources/{self.source.pk}/'
        self.mock = patch('ai.services.source_processing.llm.generate', return_value=output()).start()
        from exercises.tests.helpers import generated
        patch('ai.services.llm.generate_exercises', side_effect=generated).start()
        self.addCleanup(patch.stopall)

    def new_source(self, **kwargs):
        return SourceMaterial.objects.create(**{'user': self.user, 'source_type': 'text',
                                               'raw_text': 'Gradient descent minimizes loss.', **kwargs})

    def run_source(self, source=None):
        return process_source((source or self.source).pk, self.user)

    def test_text_prompt_multiple_subjects_and_associations(self):
        data = output()
        second = deepcopy(data['subjects'][0])
        second.update(title='Mathematics', category='mathematics')
        second['topics'].append(deepcopy(second['topics'][0]))
        second['topics'][1]['title'] = 'Calculus'
        data['subjects'].append(second)
        self.mock.return_value = data
        for kind in ('text', 'prompt'):
            source = self.new_source(source_type=kind)
            self.run_source(source)
            source.refresh_from_db()
            self.assertEqual(source.status, 'completed')
            self.assertEqual(source.concepts.count(), 3)
            self.assertEqual(source.title, 'Optimization notes')
        self.assertEqual(Subject.objects.count(), 2)
        self.assertEqual(Topic.objects.count(), 3)
        self.assertEqual(Concept.objects.count(), 3)
        self.assertEqual(self.mock.call_args.args[0], 'prompt')

    def test_completed_is_idempotent(self):
        first = self.run_source()
        self.assertEqual(self.run_source(), first)
        self.mock.assert_called_once()
        self.assertEqual(self.source.concepts.count(), 1)

    def test_teaching_request_saved_as_notes_processes_as_learning_prompt(self):
        data = output()
        data['subjects'][0]['topics'][0]['concepts'][0]['source_evidence'] = None
        self.mock.return_value = data
        raw_text = 'Teach me how supervised machine learning works.'
        for status in ('pending', 'failed'):
            with self.subTest(status=status):
                source = self.new_source(raw_text=raw_text, status=status,
                                         error_message=SOURCE_EVIDENCE_ERROR if status == 'failed' else '')
                url = f'/api/sources/{source.pk}/'
                response = self.client.post(url + 'process/')
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(self.mock.call_args.args[:2], ('prompt', raw_text))
                self.assertEqual(self.client.get(url).data['source_type'], 'prompt')
                source.refresh_from_db()
                self.assertEqual(source.status, 'completed')
                self.assertEqual(source.exercise_status, 'completed')
                self.assertEqual(source.raw_text, raw_text)
                self.assertEqual(source.concepts.get().exercises.count(), 4)

    def test_reuse_normalized_titles_and_preserve_explanations(self):
        self.run_source()
        concept = Concept.objects.get()
        data = output()
        data['subjects'][0]['title'] = '  MACHINE   LEARNING '
        data['subjects'][0]['category'] = 'mathematics'
        data['subjects'][0]['topics'][0]['title'] = 'OPTIMIZATION'
        data['subjects'][0]['topics'][0]['concepts'][0].update(
            existing_id=str(concept.pk), explanation='A different explanation')
        self.mock.return_value = data
        result = self.run_source(self.new_source(title='Keep title'))
        self.assertEqual(result['result']['concepts_reused'], 1)
        self.assertEqual(Subject.objects.get().category, 'computer_science')
        concept.refresh_from_db()
        self.assertEqual(concept.explanation, 'Updates parameters to reduce loss.')
        self.assertEqual(concept.source_materials.count(), 2)

    def test_same_title_different_meaning_not_merged(self):
        self.run_source()
        data = output()
        data['subjects'][0]['topics'][0]['concepts'][0]['explanation'] = 'Different meaning.'
        self.mock.return_value = data
        self.run_source(self.new_source())
        self.assertEqual(Concept.objects.count(), 2)

    def test_invalid_outputs_fail_before_persistence(self):
        for data in ({}, {'title': 'Nothing', 'subjects': []},
                     {**output(), 'unexpected': True}):
            self.mock.return_value = data
            with self.assertRaises(ProcessingError):
                self.run_source()
            self.source.refresh_from_db()
            self.assertEqual(self.source.status, 'failed')
            self.assertEqual(Subject.objects.count(), 0)
        data = output()
        data['subjects'][0]['category'] = 'custom_category'
        self.mock.return_value = data
        with self.assertRaises(ProcessingError):
            self.run_source()
        self.assertFalse(Subject.objects.exists())
        data = output()
        data['subjects'][0]['topics'][0]['concepts'][0]['explanation'] = '   '
        self.mock.return_value = data
        with self.assertRaises(ProcessingError):
            self.run_source()

    def test_invalid_references_and_transaction_rollback(self):
        foreign = Subject.objects.create(user=self.other, title='Secret')
        for identifier in (foreign.pk, uuid4()):
            data = output()
            data['subjects'][0]['topics'][0]['concepts'][0]['existing_id'] = str(identifier)
            self.mock.return_value = data
            with self.assertRaises(ProcessingError):
                self.run_source()
            self.assertFalse(Subject.objects.filter(user=self.user).exists())
        self.assertNotIn('Secret', str(self.mock.call_args))

    def test_wrong_parent_reference_rejected(self):
        self.run_source()
        concept = Concept.objects.get()
        data = output()
        data['subjects'][0]['topics'][0]['title'] = 'New parent'
        data['subjects'][0]['topics'][0]['concepts'][0]['existing_id'] = str(concept.pk)
        self.mock.return_value = data
        with self.assertRaises(ProcessingError):
            self.run_source(self.new_source())
        self.assertEqual(Topic.objects.count(), 1)

    def test_failure_retry_and_sanitized_detail(self):
        self.mock.side_effect = RuntimeError('SECRET provider credentials')
        response = self.client.post(self.url + 'process/')
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('SECRET', str(response.data))
        self.assertNotIn('SECRET', str(self.client.get(self.url).data))
        self.mock.side_effect = None
        self.run_source()
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'completed')

    def test_active_processing_and_stale_recovery(self):
        self.source.status = 'processing'
        self.source.processing_token = uuid4()
        self.source.processing_started_at = timezone.now()
        self.source.save()
        response = self.client.post(self.url + 'process/')
        self.assertEqual(response.status_code, 409)
        self.mock.assert_not_called()
        self.source.processing_started_at -= timedelta(hours=1)
        self.source.save()
        self.run_source()
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'completed')

    def test_superseded_worker_cannot_persist(self):
        def supersede(*args):
            SourceMaterial.objects.filter(pk=self.source.pk).update(processing_token=uuid4())
            return output()
        self.mock.side_effect = supersede
        with self.assertRaises(ProcessingError):
            self.run_source()
        self.assertEqual(Concept.objects.count(), 0)
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'processing')

    def test_status_is_processing_during_external_request(self):
        def generate(*args):
            self.source.refresh_from_db()
            self.assertEqual(self.source.status, 'processing')
            return output()
        self.mock.side_effect = generate
        self.run_source()

    def test_persistence_error_rolls_back(self):
        with patch.object(Concept.objects, 'create', side_effect=RuntimeError('secret')):
            with self.assertRaises(ProcessingError):
                self.run_source()
        self.assertEqual(Subject.objects.count(), 0)
        self.assertEqual(Concept.objects.count(), 0)

    def test_unsupported_and_size_limits(self):
        source = self.new_source(source_type='website', raw_text='', url='https://example.com')
        with self.assertRaises(ProcessingError):
            self.run_source(source)
        with override_settings(AI_MAX_SOURCE_LENGTH=3):
            self.assertEqual(self.client.post('/api/sources/', {'source_type': 'text', 'raw_text': 'long'}).status_code, 400)
            with self.assertRaises(ProcessingError):
                self.run_source()
        self.mock.assert_not_called()

    def test_api_knowledge_auth_and_isolation(self):
        response = self.client.post(self.url + 'process/')
        self.assertEqual(response.status_code, 200, response.data)
        knowledge = self.client.get(self.url + 'knowledge/')
        self.assertEqual(knowledge.status_code, 200)
        results = knowledge.json()['results']
        self.assertEqual(len(results['subjects']), 1)
        self.assertEqual(len(results['concepts']), 1)
        subject = results['subjects'][0]
        self.assertEqual(subject['illustration_key'], 'computer_science')
        self.assertNotIn('category', subject)
        self.assertEqual(results['concepts'][0]['subject'], {
            'id': subject['id'], 'title': 'Machine Learning', 'illustration_key': 'computer_science',
        })
        foreign = self.new_source(user=self.other)
        for action, method in (('process/', 'post'), ('knowledge/', 'get')):
            self.assertEqual(getattr(self.client, method)(f'/api/sources/{foreign.pk}/' + action).status_code, 404)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(self.url + 'process/').status_code, 401)
        self.assertEqual(self.client.get(self.url + 'knowledge/').status_code, 401)

    def test_processing_rate_limit(self):
        from rest_framework.throttling import ScopedRateThrottle
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {'source_process': '1/hour'}):
            self.assertEqual(self.client.post(self.url + 'process/').status_code, 200)
            self.assertEqual(self.client.post(self.url + 'process/').status_code, 429)


@override_settings(OPENAI_API_KEY='fake-test-key', OPENAI_MODEL='test-model')
class ProviderTests(APITestCase):
    def call(self):
        from ai.services.llm import generate
        return generate('text', 'notes', {})

    @patch('ai.services.llm.OpenAI')
    def test_structured_sdk_call(self, sdk):
        parsed = GeneratedKnowledge.model_validate_json(__import__('json').dumps(output()))
        sdk.return_value.__enter__.return_value.responses.parse.return_value = SimpleNamespace(
            status='completed', output=[], output_parsed=parsed)
        self.assertEqual(self.call(), parsed)
        kwargs = sdk.return_value.__enter__.return_value.responses.parse.call_args.kwargs
        self.assertFalse(kwargs['store'])
        self.assertIs(kwargs['text_format'], GeneratedKnowledge)

    @patch('ai.services.llm.OpenAI')
    def test_invalid_incomplete_refusal(self, sdk):
        for response in (SimpleNamespace(status='incomplete'),
                         SimpleNamespace(status='completed', output=[], output_parsed=None),
                         SimpleNamespace(status='completed', output=[SimpleNamespace(content=[SimpleNamespace(type='refusal')])])):
            sdk.return_value.__enter__.return_value.responses.parse.return_value = response
            with self.assertRaises(GenerationError):
                self.call()

    @patch('ai.services.llm.OpenAI')
    def test_timeout_and_rate_limit(self, sdk):
        import httpx
        from openai import APITimeoutError, RateLimitError
        request = httpx.Request('POST', 'https://example.com')
        for error, status in ((APITimeoutError(request=request), 504),
                              (RateLimitError('secret', response=httpx.Response(429, request=request), body=None), 503)):
            sdk.return_value.__enter__.return_value.responses.parse.side_effect = error
            with self.assertRaises(GenerationError) as caught:
                self.call()
            self.assertEqual(caught.exception.status_code, status)
            self.assertNotIn('secret', str(caught.exception))


class ConcurrentProcessingTests(__import__('django.test', fromlist=['TransactionTestCase']).TransactionTestCase):
    def test_only_one_simultaneous_request_reaches_provider(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from django.db import close_old_connections
        user = User.objects.create_user('concurrent@example.com')
        source = SourceMaterial.objects.create(user=user, source_type='text', raw_text='Gradient descent minimizes loss.')
        entered, release = Event(), Event()

        def generate(*args):
            entered.set()
            if not release.wait(10):
                raise RuntimeError('test synchronization timed out')
            return output()

        def worker():
            close_old_connections()
            try:
                return process_source(source.pk, User.objects.get(pk=user.pk))
            finally:
                close_old_connections()

        from exercises.tests.helpers import generated
        with patch('ai.services.llm.generate_exercises', side_effect=generated), patch('ai.services.source_processing.llm.generate', side_effect=generate) as provider:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(worker)
                try:
                    self.assertTrue(entered.wait(10))
                    with self.assertRaises(ProcessingError) as error:
                        process_source(source.pk, user)
                    self.assertEqual(error.exception.status_code, 409)
                finally:
                    release.set()
                self.assertEqual(future.result(timeout=10)['status'], 'completed')
            provider.assert_called_once()
        self.assertEqual(Concept.objects.count(), 1)
