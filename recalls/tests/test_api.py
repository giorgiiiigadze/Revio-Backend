from datetime import datetime, timedelta, timezone as utc_timezone
from unittest.mock import patch
from uuid import uuid4
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase
from exercises.models import ReviewSession
from exercises.services import practice
from exercises.tests.test_practice import fixtures
from knowledge.models import Concept
from recalls.models import RecallState, RecallReview
from recalls.services.scheduler import schedule, snapshot, VERSION
from users.models import User

NOW = datetime(2026, 12, 6, 10, tzinfo=utc_timezone.utc)
BASE = '/api/recalls/'


class RecallAPITests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('recall-api@example.com')
        self.other = User.objects.create_user('recall-api-other@example.com')
        _, self.subject, self.topic, self.concept, self.exercises = fixtures(self.user)
        self.client.force_authenticate(self.user)

    def state(self, due=NOW - timedelta(days=1), concept=None):
        values, _ = schedule(None, 'good', NOW - timedelta(days=4))
        return RecallState.objects.create(concept=concept or self.concept, **(values | {'next_review_at': due}), last_rating='good', review_count=1)

    def concept_at(self, title, due):
        concept = Concept.objects.create(topic=self.topic, title=title, explanation='Recall tests')
        return self.state(due, concept)

    def history(self, state, reviewed_at=NOW):
        session = ReviewSession.objects.create(user=self.user, scope_type='concept', scope_id=state.concept_id,
            status='completed', completed_at=reviewed_at)
        return RecallReview.objects.create(recall_state=state, session=session, concept_id_snapshot=state.concept_id,
            concept_title=state.concept.title, rating='good', reviewed_at=reviewed_at, next_due_at=state.next_review_at,
            new_scheduler_state=snapshot(state), scheduler_config={}, scheduler_version=VERSION, evidence=[])

    @patch('django.utils.timezone.now', return_value=NOW)
    def test_summary_boundaries_distinct_completion_and_next_date(self, _):
        overdue = self.state(NOW.replace(hour=0) - timedelta(seconds=1))
        self.concept_at('Due at midnight', NOW.replace(hour=0))
        self.concept_at('Due now', NOW)
        self.concept_at('Later today', NOW.replace(hour=20))
        self.concept_at('Tomorrow', NOW.replace(hour=0) + timedelta(days=1))
        self.history(overdue)
        self.history(overdue, NOW + timedelta(minutes=1))
        with self.assertNumQueries(2):
            response = self.client.get(BASE + 'summary/')
        self.assertEqual(response.status_code, 200)
        for key, count in [('overdue_count', 1), ('due_today_count', 3), ('available_now_count', 3),
                           ('upcoming_count', 1), ('completed_today_count', 1)]:
            self.assertEqual(response.data[key], count, response.data)
        self.assertEqual(response.data['next_recall_at'], NOW.replace(hour=20))
        self.assertEqual(response.data['timezone'], 'UTC')

    @patch('django.utils.timezone.now', return_value=NOW)
    def test_due_upcoming_dates_and_filters(self, _):
        self.state()
        future = self.concept_at('Future', NOW + timedelta(hours=1))
        self.concept_at('Later', NOW + timedelta(days=5))
        with self.assertNumQueries(2):
            response = self.client.get(BASE + 'due/')
        self.assertEqual(response.data['count'], 1)
        item = response.data['results'][0]
        self.assertEqual(item['subject']['id'], str(self.subject.pk))
        self.assertEqual(item['topic']['id'], str(self.topic.pk))
        result = self.client.get(BASE + 'upcoming/', {'start_date': '2026-12-06', 'end_date': '2026-12-06', 'subject_id': str(self.subject.pk)})
        self.assertEqual(result.data['count'], 1)
        self.assertEqual(result.data['results'][0]['id'], str(future.pk))

    def test_empty_schedule_and_unstarted_concept(self):
        result = self.client.get(BASE + 'summary/').data
        self.assertEqual(result['available_now_count'], 0)
        self.assertIsNone(result['next_recall_at'])
        result = self.client.get(f'/api/concepts/{self.concept.pk}/recall/').data
        self.assertEqual(result['status'], 'not_started')
        self.assertIsNone(result['recall_state'])
        self.assertEqual(self.client.get(f'/api/concepts/{self.concept.pk}/recall/history/').data['count'], 0)

    def test_tbilisi_midnight_and_zero_days(self):
        self.state(datetime(2026, 12, 6, 19, 59, tzinfo=utc_timezone.utc))
        self.concept_at('Next local day', datetime(2026, 12, 6, 20, tzinfo=utc_timezone.utc))
        result = self.client.get(BASE + 'schedule/', {'timezone': 'Asia/Tbilisi', 'start_date': '2026-12-06', 'end_date': '2026-12-08'}).data
        self.assertEqual([day['recall_count'] for day in result['days']], [1, 1, 0])

    def test_dst_short_and_long_days(self):
        for start, end in [(datetime(2026, 3, 8, 5, tzinfo=utc_timezone.utc), datetime(2026, 3, 9, 4, tzinfo=utc_timezone.utc)),
                           (datetime(2026, 11, 1, 4, tzinfo=utc_timezone.utc), datetime(2026, 11, 2, 5, tzinfo=utc_timezone.utc))]:
            RecallState.objects.all().delete()
            self.state(start)
            self.concept_at(str(start), end - timedelta(microseconds=1))
            self.concept_at(str(end), end)
            date = start.date().isoformat()
            result = self.client.get(BASE + 'schedule/', {'timezone': 'America/New_York', 'start_date': date, 'end_date': date})
            self.assertEqual(result.data['days'][0]['recall_count'], 2)

    def test_invalid_queries_and_max_range(self):
        for query in [{'timezone': 'Bad/Zone'}, {'start_date': 'bad', 'end_date': 'bad'},
                {'start_date': '2026-12-06'}, {'start_date': '2026-12-07', 'end_date': '2026-12-06'},
                {'start_date': '2026-01-01', 'end_date': '2026-04-04'}, {'unknown': 'field'},
                {'start_date': '9999-12-31', 'end_date': '9999-12-31'}, {}]:
            with self.subTest(query=query):
                self.assertEqual(self.client.get(BASE + 'schedule/', query).status_code, 400)
        result = self.client.get(BASE + 'schedule/', {'start_date': '2026-01-01', 'end_date': '2026-04-03'})
        self.assertEqual(len(result.data['days']), 93)

    def test_pagination_history_and_no_sensitive_presentation(self):
        state = self.state()
        for _ in range(21):
            self.history(state)
        result = self.client.get(f'/api/concepts/{self.concept.pk}/recall/history/').data
        self.assertEqual(result['count'], 21)
        self.assertEqual(len(result['results']), 20)
        self.assertIsNotNone(result['next'])
        self.assertEqual(len(self.client.get(result['next']).data['results']), 1)
        result = self.client.post(BASE + 'sessions/', {'request_id': str(uuid4())}, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        for key in ('correct_answer', 'snapshot', 'explanation', 'concept'):
            self.assertNotIn(key, result.data['exercises'][0])

    def test_creation_idempotency_scope_and_resume(self):
        self.state()
        data = {'request_id': str(uuid4()), 'scope_type': 'subject', 'scope_id': str(self.subject.pk)}
        first = self.client.post(BASE + 'sessions/', data, format='json')
        self.assertEqual(first.status_code, 201, first.data)
        second = self.client.post(BASE + 'sessions/', data, format='json')
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.data, second.data)
        self.assertEqual(first.data, self.client.get('/api/practice/sessions/' + first.data['id'] + '/').data)
        conflict = self.client.post(BASE + 'sessions/', data | {'size': 1}, format='json')
        self.assertEqual(conflict.status_code, 409)
        concept = self.client.post(BASE + 'sessions/', {'request_id': str(uuid4()), 'scope_type': 'concept', 'scope_id': str(self.concept.pk)}, format='json')
        self.assertEqual(concept.status_code, 201)

    def test_missing_exercises_and_empty_sessions(self):
        self.state()
        self.exercises['multiple_choice'].concept.exercises.all().delete()
        response = self.client.post(BASE + 'sessions/', {'request_id': str(uuid4())}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(str(response.data['selection_skips'][0]['reason']), 'no_usable_exercises')
        self.assertFalse(ReviewSession.objects.exists())

    def test_missing_exercises_reported_with_usable_concept(self):
        self.state()
        self.concept_at('No exercises', NOW - timedelta(days=1))
        response = self.client.post(BASE + 'sessions/', {'request_id': str(uuid4())}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['selection_skips'][0]['reason'], 'no_usable_exercises')

    def test_reject_creation_manipulation(self):
        self.state()
        for data in [{}, {'request_id': 'bad'}, {'request_id': str(uuid4()), 'scope_type': 'subject'},
                {'request_id': str(uuid4()), 'scope_id': str(self.concept.pk)},
                {'request_id': str(uuid4()), 'size': 51}, {'request_id': str(uuid4()), 'size': 0},
                {'request_id': str(uuid4()), 'rating': 'easy'}, {'request_id': str(uuid4()), 'next_review_at': '2026-12-07T00:00:00Z'}]:
            self.assertEqual(self.client.post(BASE + 'sessions/', data, format='json').status_code, 400)

    def test_cross_user_and_authentication(self):
        self.state()
        _, subject, _, concept, _ = fixtures(self.other)
        self.state(concept=concept)
        for path in (f'/api/concepts/{concept.pk}/recall/', f'/api/concepts/{concept.pk}/recall/history/',
                     BASE + 'summary/?subject_id=' + str(subject.pk), BASE + 'due/?subject_id=' + str(subject.pk)):
            self.assertEqual(self.client.get(path).status_code, 404)
        for scope_type, scope_id in [('subject', subject.pk), ('concept', concept.pk)]:
            self.assertEqual(self.client.post(BASE + 'sessions/', {'request_id': str(uuid4()), 'scope_type': scope_type,
                'scope_id': str(scope_id)}, format='json').status_code, 404)
        self.assertEqual(self.client.get(BASE + 'due/').data['count'], 1)
        self.client.force_authenticate(None)
        for path in ('summary/', 'due/', 'upcoming/', 'schedule/'):
            self.assertEqual(self.client.get(BASE + path).status_code, 401)
        self.assertEqual(self.client.get(f'/api/concepts/{self.concept.pk}/recall/').status_code, 401)
        self.assertEqual(self.client.get(f'/api/concepts/{self.concept.pk}/recall/history/').status_code, 401)
        self.assertEqual(self.client.post(BASE + 'sessions/', {}, format='json').status_code, 401)

    def test_short_learning_review_becomes_available_today(self):
        session = practice.create_session(self.user, 'concept', self.concept.pk, 4)
        from .test_integration import answer_choice
        answer_choice(self.user, session)
        practice.finalize(self.user, session.pk)
        due = RecallState.objects.get().next_review_at
        with patch('django.utils.timezone.now', return_value=due):
            result = self.client.get(BASE + 'summary/').data
        self.assertEqual(result['completed_today_count'], 1)
        self.assertEqual(result['available_now_count'], 1)

    def test_scheduler_failure_is_sanitized_and_recoverable(self):
        session = practice.create_session(self.user, 'concept', self.concept.pk, 4)
        from .test_integration import answer_choice
        answer_choice(self.user, session)
        path = f'/api/practice/sessions/{session.pk}/complete/'
        with patch('recalls.services.scheduler.schedule', side_effect=ValueError('secret diagnostic')):
            result = self.client.post(path, {}, format='json')
        self.assertEqual(result.status_code, 503)
        self.assertNotIn('secret', str(result.data))
        self.assertEqual(self.client.post(path, {}, format='json').status_code, 200)

    def test_methods_cannot_modify_state(self):
        for method in ('post', 'patch', 'put', 'delete'):
            result = getattr(self.client, method)(f'/api/concepts/{self.concept.pk}/recall/', {}, format='json')
            self.assertEqual(result.status_code, 405)

    def test_read_and_create_throttles(self):
        from rest_framework.throttling import ScopedRateThrottle
        self.state()
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {'recall_read': '1/hour', 'recall_create': '1/hour'}):
            self.assertEqual(self.client.get(BASE + 'summary/').status_code, 200)
            self.assertEqual(self.client.get(BASE + 'due/').status_code, 429)
            data = {'request_id': str(uuid4())}
            self.assertEqual(self.client.post(BASE + 'sessions/', data, format='json').status_code, 201)
            self.assertEqual(self.client.post(BASE + 'sessions/', data, format='json').status_code, 429)

    @patch('django.utils.timezone.now', return_value=NOW)
    def test_future_concepts_are_not_selected(self, _):
        self.state(NOW + timedelta(seconds=1))
        response = self.client.post(BASE + 'sessions/', {'request_id': str(uuid4())}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ReviewSession.objects.exists())

    @patch('django.utils.timezone.now', return_value=NOW)
    def test_calendar_counts_only_next_review_not_history(self, _):
        state = self.state(NOW + timedelta(days=1))
        self.history(state, NOW)
        result = self.client.get(BASE + 'schedule/', {'start_date': '2026-12-06', 'end_date': '2026-12-07'})
        self.assertEqual([d['recall_count'] for d in result.data['days']], [0, 1])

    def test_selection_has_bounded_queries_and_covers_concepts(self):
        original = self.exercises['multiple_choice']
        self.state()
        for i in range(15):
            state = self.concept_at(f'Coverage {i}', NOW - timedelta(days=1))
            type(original).objects.create(concept=state.concept, question=original.question, content=original.content,
                correct_answer=original.correct_answer, explanation=original.explanation,
                exercise_type=original.exercise_type, difficulty=original.difficulty)
        # Transaction begin/commit + user + retry + due IDs + candidate query + session + assignments + presentation.
        with self.assertNumQueries(9):
            response = self.client.post(BASE + 'sessions/', {'request_id': str(uuid4()), 'size': 12}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(response.data['exercises']), 12)
        self.assertEqual(len({e['concept_id'] for e in response.data['exercises']}), 12)

    @override_settings(PRACTICE_CANDIDATE_LIMIT=1)
    def test_missing_earliest_concept_does_not_unbound_selection(self):
        self.state(NOW - timedelta(days=1))
        self.concept_at('Earlier without exercises', NOW - timedelta(days=2))
        response = self.client.post(BASE + 'sessions/', {'request_id': str(uuid4())}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ReviewSession.objects.exists())
