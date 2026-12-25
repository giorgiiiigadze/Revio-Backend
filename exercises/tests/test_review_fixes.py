import json
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from rest_framework.test import APITestCase

from ai.evaluation import evaluate_recall
from ai.exceptions import GenerationError
from ai.exercise_schemas import RecallAnswer
from exercises.models import Exercise, ExerciseAttempt
from exercises.services import practice
from exercises.tests.helpers import generated
from exercises.tests.test_practice import ai_result, fixtures
from exercises.types import LEGACY_TYPES
from knowledge.models import Concept
from users.models import User

SESSIONS = '/api/practice/sessions/'


class ExerciseReviewFixTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('exercise-review@example.com')
        self.source, self.subject, self.topic, self.concept, self.exercises = fixtures(self.user)
        self.client.force_authenticate(self.user)

    def start(self):
        self.session = practice.create_session(self.user, 'source', self.source.pk, 12)
        self.url = f'{SESSIONS}{self.session.pk}/'

    def body(self, kind, answer, **extra):
        return {'exercise_id': str(self.exercises[kind].pk), 'submission_id': str(uuid4()), 'answer': answer, **extra}

    def post(self, action, data=None):
        # json.dumps escapes surrogates, which the test client's renderer cannot encode.
        return self.client.post(f'{self.url}{action}/', json.dumps(data or {}), content_type='application/json')

    def test_unstorable_answer_text_returns_400_and_can_be_corrected(self):
        self.start()
        for text in ('a\x00b', '\ud800'):
            for kind in ('fill_in_blank', 'active_recall'):
                self.assertEqual(self.post('answer', self.body(kind, {'text': text})).status_code, 400)
        self.assertFalse(ExerciseAttempt.objects.exists())
        self.assertEqual(self.post('answer', self.body('fill_in_blank', {'text': 'chain 🔗'})).status_code, 200)

    def test_nested_answer_returns_400(self):
        self.start()
        for depth in (500, 5000, 100000):
            body = json.dumps(self.body('fill_in_blank', 'DEEP')).replace('"DEEP"', '[' * depth + ']' * depth)
            response = self.client.post(f'{self.url}answer/', body, content_type='application/json')
            self.assertEqual(response.status_code, 400, depth)

    def test_repeated_sessions_reach_every_exercise(self):
        for number in range(9):
            concept = Concept.objects.create(topic=self.topic, title=f'Concept {number}', explanation='Text')
            concept.source_materials.add(self.source)
            batch = [{'concept_id': str(concept.pk), 'requested_types': {kind: 1 for kind in LEGACY_TYPES}}]
            for data in generated(batch)['concepts'][0]['exercises']:
                Exercise.objects.create(concept=concept, **data)
        seen = set()
        for _ in range(4):
            session = practice.create_session(self.user, 'source', self.source.pk, 12)
            seen.update(session.assignments.values_list('original_exercise_id', flat=True))
        self.assertEqual(len(seen), 40)

    def test_invalid_stored_exercise_is_left_out(self):
        invalid = self.exercises['fill_in_blank']
        Exercise.objects.filter(pk=invalid.pk).update(content={'sentence': 'The set {1,2} has {{blank}} items.'})
        for path in ('home/catalog', f'sources/{self.source.pk}/exercises', f'concepts/{self.concept.pk}/exercises',
                     f'sources/{self.source.pk}/exercises/answers'):
            response = self.client.get(f'/api/{path}/')
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(len(response.data['results']), 3, path)
        self.assertEqual(self.client.get(f'/api/exercises/{invalid.pk}/').status_code, 404)
        response = self.client.post(SESSIONS, {'scope_type': 'source', 'scope_id': str(self.source.pk)}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['total_exercises'], 3)

    def test_failed_evaluation_can_be_skipped(self):
        self.start()
        answer = self.body('active_recall', {'text': 'My answer'}, retry_failed=True)
        with patch('exercises.services.practice.evaluate', side_effect=GenerationError('Busy', 503)):
            for _ in range(3):
                self.assertEqual(self.post('answer', answer).status_code, 503)
        self.assertEqual(self.post('answer', self.body('multiple_choice', {'option_id': '1'})).status_code, 200)
        for kind in ('active_recall', 'flashcard', 'fill_in_blank'):
            self.assertEqual(self.post('skip', {'exercise_id': str(self.exercises[kind].pk)}).status_code, 200)
        response = self.post('complete')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['skipped_exercises'], 3)
        self.assertEqual(len(response.data['recall_updates']), 1)

    def test_answered_or_processing_exercise_still_cannot_be_skipped(self):
        self.start()
        self.post('answer', self.body('multiple_choice', {'option_id': '1'}))
        skip = {'exercise_id': str(self.exercises['multiple_choice'].pk)}
        self.assertEqual(self.post('skip', skip).status_code, 409)
        ExerciseAttempt.objects.update(evaluation_status='processing')
        self.assertEqual(self.post('skip', skip).status_code, 409)

    def test_unsaved_grade_marks_attempt_failed_and_retryable(self):
        self.start()
        answer = self.body('active_recall', {'text': 'My answer'}, retry_failed=True)
        with patch('ai.evaluation.llm.request_structured', return_value={**ai_result(), 'feedback': 'bad\x00byte'}):
            self.assertEqual(self.post('answer', answer).status_code, 503)
        self.assertEqual(ExerciseAttempt.objects.get().evaluation_status, 'failed')
        with patch('ai.evaluation.llm.request_structured', return_value=ai_result()):
            self.assertEqual(self.post('answer', answer).data['evaluation_status'], 'completed')

    def test_repeated_key_points_are_graded_once(self):
        answer = RecallAnswer(reference_answer='Reference', key_points=['One key point', ' One key point ', 'Other'])
        self.assertEqual(answer.key_points, ['One key point', 'Other'])
        snapshot = {'question': 'Why?', 'concept': {}, 'correct_answer': {
            'reference_answer': 'Reference', 'key_points': ['One key point', 'One key point']}}
        with patch('ai.evaluation.llm.request_structured', return_value=ai_result()) as request:
            self.assertEqual(evaluate_recall(snapshot, 'Answer')['score'], 1)
        self.assertEqual(request.call_args.args[1]['key_points'], ['One key point'])
        self.assertEqual(evaluate_recall(snapshot, '')['missing_key_points'], ['One key point'])

    def test_unknown_filters_return_400(self):
        for owner in (f'concepts/{self.concept.pk}', f'sources/{self.source.pk}'):
            for query in ('exercise_type=%00', 'difficulty=%00', 'exercise_type=quiz', 'difficulty='):
                self.assertEqual(self.client.get(f'/api/{owner}/exercises/?{query}').status_code, 400, query)
            response = self.client.get(f'/api/{owner}/exercises/?exercise_type=flashcard&difficulty=easy')
            self.assertEqual(response.data['count'], 1)
