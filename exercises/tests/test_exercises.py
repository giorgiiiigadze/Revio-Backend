from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from ai.exceptions import ProcessingError
from ai.services.source_processing import process_source
from ai.tests.test_pipeline import output
from exercises.models import Exercise
from exercises.services.generation import generate_for_source
from exercises.tests.helpers import generated
from exercises.types import LEGACY_TYPES
from knowledge.models import Subject, Topic, Concept
from sources.models import SourceMaterial
from users.models import User

class ExerciseTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('exercise@example.com')
        self.other = User.objects.create_user('other-exercise@example.com')
        self.client.force_authenticate(self.user)
        self.source = SourceMaterial.objects.create(user=self.user, source_type='text', raw_text='Notes', knowledge_generated=True)
        subject = Subject.objects.create(user=self.user, title='Subject')
        topic = Topic.objects.create(subject=subject, title='Topic')
        self.concept = Concept.objects.create(topic=topic, title='Concept', explanation='Explanation')
        self.concept.source_materials.add(self.source)
        self.provider = patch('ai.services.llm.generate_exercises', side_effect=generated).start()
        self.addCleanup(patch.stopall)
        self.url = f'/api/sources/{self.source.pk}/exercises/'

    def run_generation(self):
        return generate_for_source(self.source.pk, self.user)

    def test_all_types_and_idempotence(self):
        self.assertEqual(self.run_generation()['exercises_created'], 4)
        self.assertEqual(self.run_generation()['exercises_created'], 0)
        self.provider.assert_called_once()
        self.assertEqual(set(Exercise.objects.values_list('exercise_type', flat=True)), set(LEGACY_TYPES))
        self.source.refresh_from_db()
        self.assertEqual((self.source.status, self.source.exercise_status), ('completed', 'completed'))

    def test_model_validation(self):
        self.run_generation()
        for exercise in Exercise.objects.all():
            exercise.clean()
            for field, value in [('exercise_type', 'unknown'), ('difficulty','unknown'), ('question',' '), ('correct_answer', {})]:
                previous = getattr(exercise, field)
                setattr(exercise, field, value)
                with self.assertRaises(ValidationError):
                    exercise.save()
                setattr(exercise, field, previous)
        choice = Exercise.objects.get(exercise_type='multiple_choice')
        for content, answer in [({'options': []}, {'option_id':'1'}), (choice.content, {'option_id':'missing'})]:
            choice.content, choice.correct_answer = content, answer
            with self.assertRaises(ValidationError): choice.save()
        blank = Exercise.objects.get(exercise_type='fill_in_blank')
        blank.content = {'sentence': '{{blank}} and {{blank}}'}
        with self.assertRaises(ValidationError): blank.save()
        recall = Exercise.objects.get(exercise_type='active_recall')
        recall.correct_answer['key_points'] = []
        with self.assertRaises(ValidationError): recall.save()

    def test_normalized_duplicate_constraint(self):
        self.run_generation()
        obj = Exercise.objects.first()
        obj.pk = uuid4()
        obj.question = '  ' + obj.question.upper() + '  '
        with self.assertRaises(IntegrityError), transaction.atomic(): obj.save(force_insert=True)

    def test_invalid_batches_rollback(self):
        def invalid(batch):
            data = generated(batch)
            data['concepts'][0]['exercises'][-1]['content'] = {'secret_answer': 'hidden'}
            return data
        self.provider.side_effect = invalid
        with self.assertRaises(ProcessingError): self.run_generation()
        self.assertEqual(Exercise.objects.count(), 0)
        self.source.refresh_from_db()
        self.assertTrue(self.source.knowledge_generated)
        self.assertEqual(self.source.exercise_status, 'failed')

    def test_missing_types_wrong_references_and_duplicates(self):
        for mutation in ('missing', 'foreign', 'duplicate'):
            def invalid(batch):
                data = generated(batch)
                row = data['concepts'][0]
                if mutation == 'missing': row['exercises'].pop()
                elif mutation == 'foreign': row['concept_id'] = str(uuid4())
                else: row['exercises'][1] = dict(row['exercises'][0])
                return data
            self.provider.side_effect = invalid
            with self.assertRaises(ProcessingError): self.run_generation()
            self.assertEqual(Exercise.objects.count(), 0)

    def test_repair_only_missing(self):
        self.run_generation()
        Exercise.objects.filter(exercise_type='flashcard').delete()
        self.assertEqual(self.run_generation()['exercises_created'], 1)
        self.assertEqual(self.provider.call_args.args[0][0]['requested_types'], {'flashcard': 1})

    def test_multiple_concepts_bounded(self):
        for i in range(5):
            concept = Concept.objects.create(topic=self.concept.topic, title=f'C{i}', explanation='Explanation')
            concept.source_materials.add(self.source)
        with override_settings(EXERCISE_BATCH_SIZE=2): self.run_generation()
        self.assertEqual(self.provider.call_count, 3)
        self.assertEqual(Exercise.objects.count(), 24)
        page = self.client.get(self.url)
        self.assertEqual(page.data['count'], 24)
        self.assertEqual(len(page.data['results']), 20)
        self.assertEqual(len(self.client.get(self.url + '?page=2').data['results']), 4)

    def test_later_batch_failure_and_recovery(self):
        second = Concept.objects.create(topic=self.concept.topic, title='Second', explanation='Explanation')
        second.source_materials.add(self.source)
        calls = 0
        def fail_second(batch):
            nonlocal calls
            calls += 1
            if calls == 2: raise RuntimeError('secret')
            return generated(batch)
        self.provider.side_effect = fail_second
        with override_settings(EXERCISE_BATCH_SIZE=1):
            with self.assertRaises(ProcessingError): self.run_generation()
        self.assertEqual(Exercise.objects.count(), 4)
        self.provider.side_effect = generated
        self.assertEqual(self.run_generation()['exercises_created'], 4)
        self.assertEqual(Exercise.objects.count(), 8)

    def test_source_concept_limit_before_provider(self):
        for i in range(60):
            concept = Concept.objects.create(topic=self.concept.topic, title=f'Limit {i}', explanation='Explanation')
            concept.source_materials.add(self.source)
        with self.assertRaises(ProcessingError): self.run_generation()
        self.provider.assert_not_called()

    def test_persistence_failure(self):
        with patch.object(Exercise.objects, 'bulk_create', side_effect=RuntimeError('secret')):
            with self.assertRaises(ProcessingError): self.run_generation()
        self.assertEqual(Exercise.objects.count(), 0)

    def test_active_lease_stale_recovery_and_fencing(self):
        self.source.exercise_status = 'processing'
        self.source.exercise_started_at = timezone.now()
        self.source.save()
        with self.assertRaises(ProcessingError): self.run_generation()
        self.provider.assert_not_called()
        self.source.exercise_started_at -= timedelta(hours=1)
        self.source.save()
        def supersede(batch):
            SourceMaterial.objects.filter(pk=self.source.pk).update(exercise_token=uuid4())
            return generated(batch)
        self.provider.side_effect = supersede
        with self.assertRaises(ProcessingError): self.run_generation()
        self.assertEqual(Exercise.objects.count(), 0)

    def test_pipeline_preserves_knowledge_and_recovers(self):
        source = SourceMaterial.objects.create(user=self.user, source_type='text', raw_text='Gradient descent minimizes loss.')
        self.provider.side_effect = RuntimeError('secret provider data')
        with patch('ai.services.llm.generate', return_value=output()) as knowledge:
            with self.assertRaises(ProcessingError): process_source(source.pk, self.user)
            source.refresh_from_db()
            self.assertTrue(source.knowledge_generated)
            self.assertEqual(source.exercise_status, 'failed')
            self.assertEqual(source.concepts.count(), 1)
            self.provider.side_effect = generated
            process_source(source.pk, self.user)
            knowledge.assert_called_once()
        self.assertEqual(source.concepts.first().exercises.count(), 4)

    def test_api_pagination_filters_confidentiality_read_only(self):
        self.run_generation()
        for url in (self.url, f'/api/concepts/{self.concept.pk}/exercises/'):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data['count'], 4)
            self.assertEqual(len(self.client.get(url+'?exercise_type=flashcard&difficulty=easy').data['results']), 1)
            for row in response.data['results']:
                self.assertEqual(set(row), {'id','concept_id','exercise_type','question','content','difficulty'})
            self.assertEqual(self.client.post(url).status_code, 405)
        exercise = Exercise.objects.first()
        url = f'/api/exercises/{exercise.pk}/'
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.patch(url, {}).status_code, 405)
        self.assertEqual(self.client.delete(url).status_code, 405)
        self.client.force_authenticate(self.other)
        for target in (url, self.url, f'/api/concepts/{self.concept.pk}/exercises/', self.url+'generate/'):
            method = self.client.post if target.endswith('generate/') else self.client.get
            self.assertEqual(method(target).status_code, 404)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.post(self.url+'generate/').status_code, 401)

    def test_retry_security_and_sanitized_failure(self):
        self.assertEqual(self.client.post(self.url+'generate/', {'count':100}).status_code, 400)
        self.source.knowledge_generated = False
        self.source.save()
        self.assertEqual(self.client.post(self.url+'generate/').status_code, 409)
        self.source.knowledge_generated = True
        self.source.save()
        self.provider.side_effect = RuntimeError('SECRET')
        response = self.client.post(self.url+'generate/')
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('SECRET', str(response.data))

    def test_rate_limit(self):
        from rest_framework.throttling import ScopedRateThrottle
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {'exercise_generate':'1/hour'}):
            self.assertEqual(self.client.post(self.url+'generate/').status_code, 200)
            self.assertEqual(self.client.post(self.url+'generate/').status_code, 429)

class ExerciseProviderTests(__import__('ai.tests.test_pipeline', fromlist=['ProviderTests']).ProviderTests):
    def batch(self):
        return [{'concept_id': 'server-owned-concept', 'requested_types': {'flashcard': 1}}]

    def call(self):
        from ai.services.llm import generate_exercises
        return generate_exercises(self.batch())

    @patch('ai.services.llm.OpenAI')
    def test_structured_sdk_call(self, sdk):
        from types import SimpleNamespace
        from ai.exercise_schemas import GeneratedExercises, exercise_batch_schema
        from exercises.tests.helpers import slotted
        parsed = exercise_batch_schema(self.batch()).model_validate(slotted(self.batch()))
        sdk.return_value.__enter__.return_value.responses.parse.return_value = SimpleNamespace(status='completed', output=[], output_parsed=parsed)
        self.assertEqual(self.call(), GeneratedExercises.model_validate(generated(self.batch())))
        kwargs = sdk.return_value.__enter__.return_value.responses.parse.call_args.kwargs
        self.assertFalse(kwargs['store'])
        self.assertEqual(kwargs['text_format'].__name__, 'GeneratedExerciseBatch')


class ConcurrentExerciseTests(__import__('django.test', fromlist=['TransactionTestCase']).TransactionTestCase):
    def test_shared_concepts_have_one_active_provider_and_no_open_transaction(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from django.db import close_old_connections, connection
        user = User.objects.create_user('exercise-concurrent@example.com')
        subject = Subject.objects.create(user=user, title='Subject')
        topic = Topic.objects.create(subject=subject, title='Topic')
        concept = Concept.objects.create(topic=topic, title='Concept', explanation='Explanation')
        sources = [SourceMaterial.objects.create(user=user, source_type='text', raw_text='Notes', knowledge_generated=True) for _ in range(2)]
        concept.source_materials.add(*sources)
        entered, release = Event(), Event()
        def provider(batch):
            self.assertFalse(connection.in_atomic_block)
            entered.set()
            if not release.wait(10): raise RuntimeError('Test synchronization timeout')
            return generated(batch)
        def worker():
            close_old_connections()
            try: return generate_for_source(sources[0].pk, User.objects.get(pk=user.pk))
            finally: close_old_connections()
        with patch('ai.services.llm.generate_exercises', side_effect=provider) as mocked:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(worker)
                try:
                    self.assertTrue(entered.wait(10))
                    for source in sources:
                        with self.assertRaises(ProcessingError) as error: generate_for_source(source.pk, user)
                        self.assertEqual(error.exception.status_code, 409)
                finally: release.set()
                self.assertEqual(future.result(timeout=10)['exercises_created'], 4)
            self.assertEqual(generate_for_source(sources[1].pk, user)['exercises_created'], 0)
            mocked.assert_called_once()
        self.assertEqual(Exercise.objects.count(), 4)


class ExerciseSchemaCompatibilityTests(__import__('django.test', fromlist=['SimpleTestCase']).SimpleTestCase):
    def test_sdk_schema_uses_supported_union(self):
        from ai.exercise_schemas import GeneratedExercises
        from openai.lib._pydantic import to_strict_json_schema
        schema = to_strict_json_schema(GeneratedExercises)
        items = schema['$defs']['ConceptExercises']['properties']['exercises']['items']
        self.assertIn('anyOf', items)
        self.assertNotIn('oneOf', items)
        self.assertNotIn('discriminator', items)
        for name in ('Choice', 'Flashcard', 'Blank', 'Recall'):
            variant = schema['$defs'][name]
            self.assertEqual(next(iter(variant['properties'])), 'exercise_type')
            self.assertFalse(variant['additionalProperties'])

    def test_union_still_rejects_mismatched_answer_shape(self):
        from ai.exercise_schemas import GeneratedExercises
        from pydantic import ValidationError
        data = generated([{'concept_id': str(uuid4()), 'requested_types': {'flashcard': 1}}])
        data['concepts'][0]['exercises'][0]['correct_answer'] = {'option_id': 'a'}
        with self.assertRaises(ValidationError):
            GeneratedExercises.model_validate(data)
