from datetime import datetime, timezone as utc_timezone
from uuid import uuid4

from django.core.cache import cache
from rest_framework.test import APITestCase

from exercises.tests.test_practice import fixtures
from recalls.models import RecallState
from recalls.services.scheduler import schedule
from users.models import User


class RecallReviewFixTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('recall-review@example.com')
        concept = fixtures(self.user)[3]
        values, _ = schedule(None, 'good', datetime(2026, 11, 1, tzinfo=utc_timezone.utc))
        values['next_review_at'] = datetime(2026, 12, 1, 20, tzinfo=utc_timezone.utc)
        RecallState.objects.create(concept=concept, **values, last_rating='good', review_count=1)
        self.client.force_authenticate(self.user)

    def test_calendar_accepts_timezone_aliases_and_uses_local_dates(self):
        for zone, counts in (('Asia/Calcutta', [0, 1]), ('Asia/Kolkata', [0, 1]), ('US/Pacific', [1, 0]),
                             ('Europe/Kiev', [1, 0])):
            response = self.client.get('/api/recalls/schedule/', {
                'start_date': '2026-12-01', 'end_date': '2026-12-02', 'timezone': zone})
            self.assertEqual(response.status_code, 200, zone)
            self.assertEqual([day['recall_count'] for day in response.data['days']], counts, zone)

    def test_session_history_returns_null_scope_for_general_recall(self):
        # The fixture's due date is fixed, so make it due regardless of the current date.
        RecallState.objects.update(next_review_at=datetime(2026, 11, 2, tzinfo=utc_timezone.utc))
        created = self.client.post('/api/recalls/sessions/', {'request_id': str(uuid4())}, format='json')
        self.assertEqual(created.status_code, 201)
        history = self.client.get('/api/practice/sessions/').data['results']
        self.assertIsNone(history[0]['scope_id'])
