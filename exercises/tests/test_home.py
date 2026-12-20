from uuid import uuid4

from rest_framework.test import APITestCase

from exercises.services import practice
from exercises.tests.test_practice import fixtures
from sources.models import SourceMaterial
from users.models import User


class HomeTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('home-test@example.invalid')
        source, subject, topic, concept, exercises = fixtures(self.user)
        self.source, self.subject, self.concept, self.exercises = source, subject, concept, exercises
        self.other = User.objects.create_user('home-other@example.invalid')
        fixtures(self.other)
        self.client.force_authenticate(self.user)

    def test_catalog_ownership_deduplication_and_labels(self):
        newer = SourceMaterial.objects.create(user=self.user, source_type='text', raw_text='Notes', title='Newer')
        self.concept.source_materials.add(newer)
        response = self.client.get('/api/home/catalog/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 4)
        for row in response.data['results']:
            self.assertEqual(row['source_title'], 'Newer')
            self.assertEqual(str(row['subject_id']), str(self.subject.pk))
            self.assertEqual(row['concept_title'], self.concept.title)
            self.assertEqual(set(row['exercise']), {'id', 'concept_id', 'exercise_type', 'question', 'content', 'difficulty'})
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get('/api/home/catalog/').data['count'], 4)

    def test_catalog_includes_exercises_after_source_deletion(self):
        self.source.delete()
        response = self.client.get('/api/home/catalog/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 4)
        for row in response.data['results']:
            self.assertEqual(row['source_title'], 'Practice')
            self.assertEqual(str(row['subject_id']), str(self.subject.pk))
        self.assertEqual(
            {row['exercise']['id'] for row in response.data['results']},
            {str(exercise.pk) for exercise in self.exercises.values()},
        )

    def test_progress_completed_and_latest_resume(self):
        active = practice.create_session(self.user, 'source', self.source.pk, 4)
        flash = self.exercises['flashcard']
        choice = self.exercises['multiple_choice']
        practice.submit(self.user, active.pk, choice.pk, uuid4(), {'option_id': choice.correct_answer['option_id']})
        practice.reveal_or_skip(self.user, active.pk, flash.pk, reveal=True)
        response = self.client.get('/api/home/progress/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['completed_exercise_ids'], [choice.pk])
        self.assertEqual(len(response.data['sessions']), 1)
        resume = response.data['sessions'][0]
        self.assertEqual(resume['session_id'], active.pk)
        self.assertEqual(resume['exercise_id'], flash.pk)
        self.assertEqual(resume['remaining_exercises'], 3)
        self.assertEqual(resume['total_exercises'], 4)
        practice.finalize(self.user, active.pk, abandon=True)
        response = self.client.get('/api/home/progress/')
        self.assertEqual(response.data['completed_exercise_ids'], [choice.pk])
        self.assertEqual(response.data['sessions'], [])
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get('/api/home/progress/').data, {'completed_exercise_ids': [], 'sessions': []})
