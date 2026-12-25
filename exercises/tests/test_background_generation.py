from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from celery.exceptions import Retry
from celery.signals import celeryd_init
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from kombu.exceptions import OperationalError
from rest_framework.test import APITestCase

from ai.exceptions import GenerationError
from ai.tests.test_pipeline import output
from exercises.models import Exercise
from exercises.services.generation import generate_for_source
from exercises.tasks import MAX_CONFLICTS, MAX_FAILURES, generate_additional_exercises
from exercises.tests.helpers import slotted
from exercises.tests.test_structured_practice import example
from exercises.types import STRUCTURED_TYPES
from knowledge.models import Concept
from sources.models import SourceMaterial
from users.models import User

QUEUE = 'exercises.tasks.generate_additional_exercises.apply_async'


def provide(prompt, payload, schema):
    """Provider stand-in that returns every requested type, basic or additional."""
    batch = [{**concept, 'concept_id': slot} for slot, concept in payload['concepts'].items()]
    result = slotted(batch)
    for slot, concept in payload['concepts'].items():
        for kind in concept.get('optional_types', ()):
            result['concepts'][slot][kind] = [example(kind)]
    return result


@override_settings(CELERY_BROKER_URL='memory://', STRUCTURED_EXERCISES_ENABLED=True)
class BackgroundGenerationTests(APITestCase):
    headers = {'HTTP_X_REVIO_EXERCISE_FORMATS': '2'}

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('background@example.com')
        self.client.force_authenticate(self.user)
        self.source = self.new_source()
        patch('ai.services.source_processing.llm.generate', return_value=output()).start()
        self.provider = patch('ai.services.llm.request_structured', side_effect=provide).start()
        self.queue = patch(QUEUE).start()
        self.addCleanup(patch.stopall)

    def new_source(self, **fields):
        return SourceMaterial.objects.create(user=self.user, source_type='text',
                                             raw_text='Gradient descent minimizes loss.', **fields)

    def process(self, source=None, headers=None):
        source = source or self.source
        return self.client.post(f'/api/sources/{source.pk}/process/', **(self.headers if headers is None else headers))

    def detail(self):
        return self.client.get(f'/api/sources/{self.source.pk}/', **self.headers).data

    def run_task(self, *counts):
        generate_additional_exercises.run(str(self.source.pk), *counts)

    def test_extras_are_added_in_the_background_after_processing(self):
        self.assertEqual(self.process().status_code, 200)
        self.assertEqual(Exercise.objects.count(), 4)
        self.queue.assert_called_once_with(args=[str(self.source.pk)], retry=False)
        waiting = self.detail()
        self.assertEqual(waiting['status'], 'completed')
        self.assertTrue(waiting['additional_exercises_pending'])
        self.assertFalse(waiting['can_generate_more_exercises'])

        self.run_task()
        self.assertEqual(set(Exercise.objects.filter(exercise_type__in=STRUCTURED_TYPES)
                             .values_list('exercise_type', flat=True)), set(STRUCTURED_TYPES))
        done = self.detail()
        self.assertFalse(done['additional_exercises_pending'])
        self.assertFalse(done['can_generate_more_exercises'])

        calls = self.provider.call_count
        self.run_task()
        self.process()
        self.assertEqual(self.provider.call_count, calls)
        self.queue.assert_called_once()

    def test_recovery_endpoint_also_queues_extras(self):
        self.provider.side_effect = GenerationError('Busy', 503)
        self.assertEqual(self.process().status_code, 503)
        self.queue.assert_not_called()
        self.provider.side_effect = provide
        response = self.client.post(f'/api/sources/{self.source.pk}/exercises/generate/', **self.headers)
        self.assertEqual(response.status_code, 200)
        self.queue.assert_called_once()

    def test_extras_are_not_queued_when_unsupported_or_unavailable(self):
        self.process(headers={})
        for overrides in ({'CELERY_BROKER_URL': ''}, {'STRUCTURED_EXERCISES_ENABLED': False}):
            with override_settings(**overrides):
                self.assertEqual(self.process(self.new_source()).status_code, 200)
        self.queue.assert_not_called()

    def test_unreachable_broker_keeps_the_manual_option(self):
        self.queue.side_effect = OperationalError('down')
        self.assertEqual(self.process().status_code, 200)
        self.assertFalse(self.detail()['additional_exercises_pending'])
        self.assertTrue(self.detail()['can_generate_more_exercises'])

    def test_lost_job_restores_the_manual_option(self):
        self.process()
        SourceMaterial.objects.update(structured_exercises_queued_at=timezone.now() - timedelta(hours=2))
        self.assertTrue(self.detail()['can_generate_more_exercises'])

    def test_conflicts_and_failures_retry_within_limits(self):
        self.process()
        self.provider.side_effect = GenerationError('Busy', 503)
        with patch.object(generate_additional_exercises, 'retry', side_effect=Retry()) as retry:
            with self.assertRaises(Retry):
                self.run_task()
            self.assertEqual(retry.call_args.kwargs['args'], [str(self.source.pk), 0, 1])
            self.assertTrue(self.detail()['additional_exercises_pending'])
            self.run_task(0, MAX_FAILURES)
            self.assertEqual(retry.call_count, 1)
            self.assertTrue(self.detail()['can_generate_more_exercises'])

            self.new_source(knowledge_generated=True, status='processing', exercise_status='processing',
                            exercise_token=uuid4(), exercise_started_at=timezone.now())
            with self.assertRaises(Retry):
                self.run_task()
            self.assertEqual(retry.call_args.kwargs['args'], [str(self.source.pk), 1, 0])
            self.run_task(MAX_CONFLICTS, 0)
            self.assertEqual(retry.call_count, 2)

    def test_new_source_interrupts_extras_which_then_resume(self):
        self.process()
        other = self.new_source()
        interrupted = []

        def provide_while_learner_adds_a_source(prompt, payload, schema):
            if not interrupted:
                interrupted.append(True)
                self.assertEqual(self.process(other).status_code, 200)
            return provide(prompt, payload, schema)

        self.provider.side_effect = provide_while_learner_adds_a_source
        with patch.object(generate_additional_exercises, 'retry', side_effect=Retry()) as retry:
            with self.assertRaises(Retry):
                self.run_task()
        self.assertEqual(retry.call_args.kwargs['args'], [str(self.source.pk), 1, 0])
        self.assertFalse(Exercise.objects.filter(exercise_type__in=STRUCTURED_TYPES).exists())
        other.refresh_from_db()
        self.assertEqual(other.status, 'completed')

        self.run_task(1, 0)
        self.assertEqual(Exercise.objects.filter(exercise_type__in=STRUCTURED_TYPES).count(), 4)

    def test_extras_do_not_interrupt_other_work(self):
        self.process()
        busy = self.new_source(knowledge_generated=True, status='processing', exercise_status='processing',
                               exercise_token=uuid4(), exercise_started_at=timezone.now())
        response = self.client.post(f'/api/sources/{self.source.pk}/exercises/generate-more/', **self.headers)
        self.assertEqual(response.status_code, 409)
        busy.refresh_from_db()
        self.assertEqual(busy.exercise_status, 'processing')

    def test_deleted_source_or_inactive_user_ends_the_job(self):
        self.process()
        calls = self.provider.call_count
        User.objects.update(is_active=False)
        self.run_task()
        SourceMaterial.objects.all().delete()
        self.run_task()
        self.assertEqual(self.provider.call_count, calls)
        self.assertEqual(Concept.objects.count(), 1)


class WorkerStartupTests(SimpleTestCase):
    def test_worker_without_a_broker_stops_with_a_clear_message(self):
        with override_settings(CELERY_BROKER_URL=''), self.assertRaisesMessage(SystemExit, 'Set REDIS_URL'):
            celeryd_init.send(sender='worker')
        with override_settings(CELERY_BROKER_URL='redis://127.0.0.1:6379/0'):
            celeryd_init.send(sender='worker')
