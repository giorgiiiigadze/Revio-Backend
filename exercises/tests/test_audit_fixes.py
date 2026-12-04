from copy import deepcopy
from unittest.mock import patch
from django.test import TestCase, override_settings
from rest_framework.test import APITestCase
from django.db import IntegrityError, transaction
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from exercises.tests import test_exercises as fixtures
from exercises.tests.helpers import generated
from exercises.models import Exercise
from exercises.validators import exercise_key
from ai.exceptions import ProcessingError

class AuditExerciseTests(APITestCase):
    setUp = fixtures.ExerciseTests.setUp
    run_generation = fixtures.ExerciseTests.run_generation

    @override_settings(EXERCISES_PER_TYPE=2)
    def test_distinct_blank_sentences_with_same_instruction(self):
        def provider(batch):
            data = generated(batch)
            for row in data['concepts']:
                blanks = [e for e in row['exercises'] if e['exercise_type'] == 'fill_in_blank']
                for i, blank in enumerate(blanks):
                    blank['question'] = 'Complete the sentence.'
                    blank['content']['sentence'] = f'Context {i} uses the {{{{blank}}}} rule.'
            return data
        self.provider.side_effect = provider
        self.assertEqual(self.run_generation()['exercises_created'], 8)
        self.assertEqual(self.run_generation()['exercises_created'], 0)
        self.provider.assert_called_once()

    @override_settings(EXERCISES_PER_TYPE=2)
    def test_genuine_duplicates_rejected(self):
        def provider(batch):
            data = generated(batch)
            for row in data['concepts']:
                blanks = [e for e in row['exercises'] if e['exercise_type'] == 'fill_in_blank']
                blanks[1].update(deepcopy(blanks[0]))
            return data
        self.provider.side_effect = provider
        with self.assertRaises(ProcessingError): self.run_generation()
        self.assertEqual(Exercise.objects.count(), 0)

    def test_normalization_and_option_order(self):
        a = {'options': [{'id': 'a', 'text': ' ONE '}, {'id': 'b', 'text': 'Two'}]}
        b = {'options': [{'id': 'z', 'text': 'two'}, {'id': 'x', 'text': 'one'}]}
        self.assertEqual(exercise_key('multiple_choice', ' Q  ', a), exercise_key('multiple_choice', 'q', b))
        self.assertNotEqual(exercise_key('flashcard', 'q', {}), exercise_key('active_recall', 'q', {}))

    def test_access_token_factory_does_not_persist_refresh(self):
        before = OutstandingToken.objects.count()
        from rest_framework.test import APIClient
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.user)}')
        self.assertEqual(client.get(self.url).status_code, 200)
        self.assertEqual(OutstandingToken.objects.count(), before)


from django.test import TransactionTestCase
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from users.models import User
from knowledge.models import Subject, Topic, Concept

class IdentityMigrationTests(TransactionTestCase):
    def test_existing_data_preserved_and_rehashed(self):
        executor = MigrationExecutor(connection)
        executor.migrate([('exercises', '0001_initial')])
        try:
            user = User.objects.create_user('migration@example.com')
            subject = Subject.objects.create(user=user, title='Subject')
            topic = Topic.objects.create(subject=subject, title='Topic')
            concept = Concept.objects.create(topic=topic, title='Concept', explanation='Explanation')
            old = executor.loader.project_state([('exercises', '0001_initial')]).apps.get_model('exercises', 'Exercise')
            row = old.objects.create(concept_id=concept.pk, exercise_type='fill_in_blank', question='Complete.',
                question_hash='legacy', content={'sentence': 'The {{blank}} rule.'}, correct_answer={'accepted_answers': ['chain']},
                explanation='Explanation', difficulty='easy')
            executor = MigrationExecutor(connection)
            executor.migrate([('exercises', '0002_exercise_identity')])
            current = Exercise.objects.get(pk=row.pk)
            self.assertEqual(current.content, row.content)
            self.assertEqual(current.correct_answer, row.correct_answer)
            self.assertEqual(current.question_hash, exercise_key(current.exercise_type, current.question, current.content))
        finally:
            latest = MigrationExecutor(connection)
            latest.migrate(latest.loader.graph.leaf_nodes())
