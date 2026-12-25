from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from ai.exceptions import GenerationError
from exercises.models import Exercise
from exercises.tests.test_practice import BASE, fixtures
from exercises.types import LEGACY_TYPES, STRUCTURED_TYPES
from recalls.models import RecallReview, RecallState
from users.models import User


def options(prefix, labels):
    return [{'id': f'{prefix}{index}', 'text': label} for index, label in enumerate(labels, 1)]


def example(kind):
    terms = options('l', ['Nucleus', 'Cell wall', 'Chloroplast', 'Vacuole'])
    parts = options('r', ['Stores DNA', 'Provides structure', 'Uses light', 'Stores water'])
    steps = options('s', ['Gather the ingredients', 'Mix the ingredients', 'Bake the mixture'])
    choices = options('c', ['Oxygen', 'Glucose', 'Nitrogen', 'Iron'])
    content, answer = {
        'matching': ({'left': terms, 'right': parts}, {'right_ids': ['r1', 'r2', 'r3', 'r4']}),
        'ordering': ({'items': steps}, {'item_ids': ['s1', 's2', 's3']}),
        'select_all': ({'options': choices}, {'option_ids': ['c1', 'c2']}),
        'multi_blank': ({'segments': ['Plants produce ', ' and ', '.']},
                        {'blanks': [{'accepted_answers': ['oxygen']}, {'accepted_answers': ['glucose']}]}),
    }[kind]
    return {
        'exercise_type': kind, 'question': f'Answer the {kind} question.',
        'content': content, 'correct_answer': answer,
        'difficulty': 'easy', 'explanation': 'Review what happens in this example.',
    }


class StructuredPracticeTests(APITestCase):
    headers = {'HTTP_X_REVIO_EXERCISE_FORMATS': '2'}

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('structured@example.com')
        self.source, _, _, self.concept, _ = fixtures(self.user)
        self.source.knowledge_generated = True
        self.source.status = self.source.exercise_status = 'completed'
        self.source.save()
        self.client.force_authenticate(self.user)

    def start(self, headers=None):
        response = self.client.post(BASE, {'scope_type': 'source', 'scope_id': str(self.source.pk)},
                                    format='json', **(self.headers if headers is None else headers))
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def test_structured_grading_retry_resume_and_recall(self):
        for kind in STRUCTURED_TYPES:
            Exercise.objects.create(concept=self.concept, **example(kind))
        session = self.start()
        url = BASE + session['id'] + '/'
        rows = {row['exercise_type']: row for row in session['exercises']}
        self.assertEqual(set(rows), set(LEGACY_TYPES + STRUCTURED_TYPES))
        self.assertNotEqual([item['id'] for item in rows['ordering']['content']['items']], ['s1', 's2', 's3'])
        self.assertNotEqual([item['id'] for item in rows['matching']['content']['right']], ['r1', 'r2', 'r3', 'r4'])
        cases = [
            ('matching', {'right_ids': ['r1', 'r2', 'r3', '']}, .75),
            ('ordering', {'item_ids': ['s1', 's2', 's3']}, 1),
            ('select_all', {'option_ids': ['c2']}, .5),
            ('multi_blank', {'texts': [' OXYGEN ', 'wrong']}, .5),
        ]
        for kind, answer, score in cases:
            row = rows[kind]
            self.assertNotIn('correct_answer', row)
            request = {'exercise_id': row['id'], 'submission_id': str(uuid4()), 'answer': answer}
            for malformed in ({}, {next(iter(answer)): [None]}, {next(iter(answer)): ['foreign']},
                              {next(iter(answer)): ['bad'] * 7}):
                rejected = self.client.post(url + 'answer/', {**request, 'answer': malformed},
                                            format='json', **self.headers)
                self.assertEqual(rejected.status_code, 400, (kind, rejected.data))
            result = self.client.post(url + 'answer/', request, format='json', **self.headers)
            self.assertEqual(result.status_code, 200, result.data)
            self.assertEqual(result.data['score'], score)
            self.assertEqual(result.data['submitted_answer'], answer)
            self.assertTrue(result.data['correct_answer']['reference_answer'])
            self.assertEqual(self.client.post(url + 'answer/', request, format='json', **self.headers).data, result.data)
        resumed = self.client.get(url, **self.headers).data
        self.assertEqual(resumed['answered_exercises'], 4)
        for row in resumed['exercises']:
            self.assertEqual(row['content'], rows[row['exercise_type']]['content'])
            if row['exercise_type'] in LEGACY_TYPES:
                self.assertEqual(self.client.post(url + 'skip/', {'exercise_id': row['id']},
                                                  format='json', **self.headers).status_code, 200)
        result = self.client.post(url + 'complete/', {}, format='json', **self.headers)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['partially_correct_answers'], 3)
        self.assertEqual(result.data['recall_updates'][0]['rating'], 'hard')
        self.assertEqual(self.client.post(url + 'complete/', {}, format='json', **self.headers).data, result.data)
        self.assertEqual(RecallReview.objects.get().rating_policy_version, 2)

        RecallState.objects.update(next_review_at=timezone.now() - timedelta(seconds=1))
        Exercise.objects.filter(exercise_type__in=LEGACY_TYPES).delete()
        body = {'request_id': str(uuid4()), 'scope_type': 'concept', 'scope_id': str(self.concept.pk)}
        recall = self.client.post('/api/recalls/sessions/', body, format='json', **self.headers)
        self.assertEqual(recall.status_code, 201, recall.data)
        self.assertIn(recall.data['exercises'][0]['exercise_type'], STRUCTURED_TYPES)

    def test_old_clients_can_keep_practicing_with_an_extended_session_saved(self):
        Exercise.objects.create(concept=self.concept, **example('matching'))
        extended = self.start()
        legacy = self.start(headers={})
        self.assertEqual({row['exercise_type'] for row in legacy['exercises']}, set(LEGACY_TYPES))
        self.assertEqual(self.client.get(BASE + extended['id'] + '/').status_code, 409)
        for query in ('', '?status=in_progress'):
            self.assertEqual([row['id'] for row in self.client.get(BASE + query).data['results']], [legacy['id']])
        self.assertEqual(self.client.get(BASE, **self.headers).data['count'], 2)
        self.assertEqual(self.client.get('/api/home/catalog/').data['count'], 4)
        self.assertEqual(self.client.get('/api/home/catalog/', **self.headers).data['count'], 5)

    def test_generated_answer_preview_is_source_owned_and_separate_from_practice(self):
        for kind in STRUCTURED_TYPES:
            Exercise.objects.create(concept=self.concept, **example(kind))
        url = f'/api/sources/{self.source.id}/exercises/'
        response = self.client.get(url + 'answers/', **self.headers)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['count'], 8)
        answers = {row['question']: row for row in response.data['results']}
        self.assertIn('Nucleus → Stores DNA', answers['Answer the matching question.']['correct_answer_text'])
        ordering = answers['Answer the ordering question.']['correct_answer_text']
        self.assertEqual(ordering, '1. Gather the ingredients\n2. Mix the ingredients\n3. Bake the mixture')
        self.assertEqual(answers['Answer the multi_blank question.']['correct_answer_text'], '1. oxygen\n2. glucose')
        self.assertEqual(answers['Answer the select_all question.']['correct_answer_text'], 'Oxygen\nGlucose')
        for row in self.client.get(url, **self.headers).data['results']:
            self.assertNotIn('correct_answer_text', row)
            self.assertNotIn('correct_answer', row)
        for row in self.start()['exercises']:
            self.assertNotIn('correct_answer_text', row)
            self.assertNotIn('correct_answer', row)

        self.client.force_authenticate(User.objects.create_user('another-owner@example.com'))
        self.assertEqual(self.client.get(url + 'answers/', **self.headers).status_code, 404)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(url + 'answers/', **self.headers).status_code, 401)

    @override_settings(STRUCTURED_EXERCISES_ENABLED=True)
    @patch('ai.services.llm.request_structured')
    def test_generation_is_additive_optional_and_retry_safe(self, provider):
        url = f'/api/sources/{self.source.id}/exercises/generate-more/'
        self.assertEqual(self.client.post(url, {}, format='json').status_code, 404)
        provider.side_effect = GenerationError('Temporary failure.', 503)
        self.assertEqual(self.client.post(url, {}, format='json', **self.headers).status_code, 503)
        self.source.refresh_from_db()
        self.assertEqual(self.source.exercise_status, 'completed')
        self.assertTrue(self.client.get(f'/api/sources/{self.source.id}/', **self.headers)
                        .data['can_generate_more_exercises'])
        self.assertEqual(self.concept.exercises.count(), 4)

        provider.side_effect = None
        provider.return_value = {'concepts': {'concept_1': {
            'matching': [example('matching')], 'ordering': [], 'select_all': [], 'multi_blank': [],
        }}}
        result = self.client.post(url, {}, format='json', **self.headers)
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['exercises_created'], 1)
        self.assertEqual(self.client.post(url, {}, format='json', **self.headers).data['exercises_created'], 0)
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(self.concept.exercises.count(), 5)
        self.assertFalse(self.client.get(f'/api/sources/{self.source.id}/', **self.headers)
                         .data['can_generate_more_exercises'])
