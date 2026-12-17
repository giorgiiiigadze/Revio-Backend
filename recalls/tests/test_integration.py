from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4
from django.db import IntegrityError, close_old_connections, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient
from exercises.models import ReviewSession, ExerciseAttempt
from exercises.services import practice
from exercises.tests.test_practice import fixtures
from recalls.models import RecallState, RecallReview
from recalls.services.scheduling import SchedulingUnavailable
from recalls.services.sessions import create_recall
from recalls.services.scheduler import schedule
from users.models import User


def answer_choice(user, session, correct=True):
    for assignment in session.assignments.all():
        if assignment.snapshot['exercise_type'] == 'multiple_choice':
            practice.submit(user, session.pk, assignment.original_exercise_id, uuid4(), {'option_id': '1' if correct else '0'})
        else:
            practice.reveal_or_skip(user, session.pk, assignment.original_exercise_id)


class IntegrationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('recall@example.com')
        self.source, self.subject, self.topic, self.concept, self.exercises = fixtures(self.user)

    def session(self, correct=True):
        session = practice.create_session(self.user, 'concept', self.concept.pk, 4)
        answer_choice(self.user, session, correct)
        return session

    def test_initial_completion_and_immutable_retry(self):
        self.assertFalse(RecallState.objects.exists())
        session = self.session()
        result = practice.finalize(self.user, session.pk)
        self.assertEqual(result['recall_updates'][0]['rating'], 'good')
        state = RecallState.objects.get()
        self.assertEqual(state.review_count, 1)
        review = RecallReview.objects.get()
        self.assertEqual(len(review.evidence), 1)
        self.assertEqual(review.scheduler_config['desired_retention'], .9)
        self.assertEqual(practice.finalize(self.user, session.pk), result)
        self.assertEqual(RecallReview.objects.count(), 1)

    def test_first_failure_enters_learning(self):
        session = self.session(False)
        practice.finalize(self.user, session.pk)
        self.assertEqual(RecallState.objects.get().last_rating, 'again')
        self.assertEqual(RecallState.objects.get().lapse_count, 0)

    def test_mixed_attempts_one_event(self):
        session = practice.create_session(self.user, 'concept', self.concept.pk, 4)
        practice.submit(self.user, session.pk, self.exercises['multiple_choice'].pk, uuid4(), {'option_id': '1'})
        practice.submit(self.user, session.pk, self.exercises['fill_in_blank'].pk, uuid4(), {'text': 'wrong'})
        practice.reveal_or_skip(self.user, session.pk, self.exercises['flashcard'].pk, reveal=True)
        practice.submit(self.user, session.pk, self.exercises['flashcard'].pk, uuid4(), {'rating': 'easy'})
        practice.reveal_or_skip(self.user, session.pk, self.exercises['active_recall'].pk)
        result = practice.finalize(self.user, session.pk)
        self.assertEqual(result['recall_updates'][0]['rating'], 'again')
        self.assertEqual(len(RecallReview.objects.get().evidence), 3)

    def test_all_skipped_and_abandoned(self):
        session = practice.create_session(self.user, 'concept', self.concept.pk, 4)
        for assignment in session.assignments.all():
            practice.reveal_or_skip(self.user, session.pk, assignment.original_exercise_id)
        result = practice.finalize(self.user, session.pk)
        self.assertEqual(result['recall_skips'][0]['reason'], 'no_eligible_evidence')
        practice.finalize(self.user, self.session().pk, abandon=True)
        self.assertFalse(RecallState.objects.exists())

    def test_stale_overlap_is_reported(self):
        first, second = self.session(), self.session()
        practice.finalize(self.user, second.pk)
        result = practice.finalize(self.user, first.pk)
        self.assertEqual(result['recall_skips'][0]['reason'], 'stale_session')
        self.assertEqual(RecallReview.objects.count(), 1)

    def test_rollback_and_retry(self):
        session = self.session()
        with patch('recalls.services.scheduler.schedule', side_effect=ValueError('private diagnostic')):
            with self.assertRaises(SchedulingUnavailable):
                practice.finalize(self.user, session.pk)
        session.refresh_from_db()
        self.assertEqual(session.status, 'in_progress')
        self.assertEqual(ExerciseAttempt.objects.count(), 1)
        self.assertFalse(RecallState.objects.exists())
        self.assertTrue(practice.finalize(self.user, session.pk)['recall_updates'])

    def test_partial_batch_rollback(self):
        second = type(self.concept).objects.create(topic=self.topic, title='Second', explanation='Another concept')
        exercise = self.exercises['multiple_choice']
        type(exercise).objects.create(concept=second, exercise_type=exercise.exercise_type, question=exercise.question,
            correct_answer=exercise.correct_answer, content=exercise.content, explanation=exercise.explanation, difficulty=exercise.difficulty)
        session = practice.create_session(self.user, 'subject', self.subject.pk, 12)
        answer_choice(self.user, session)
        with patch('recalls.services.scheduler.schedule', side_effect=[schedule(None, 'good', timezone.now()), ValueError('failure')]):
            with self.assertRaises(SchedulingUnavailable):
                practice.finalize(self.user, session.pk)
        self.assertFalse(RecallState.objects.exists())
        self.assertFalse(RecallReview.objects.exists())

    def test_deleted_content_preserves_results_and_history(self):
        first = self.session()
        practice.finalize(self.user, first.pk)
        second = self.session()
        client = APIClient()
        client.force_authenticate(self.user)
        self.assertEqual(client.delete(f'/api/concepts/{self.concept.pk}/').status_code, 204)
        self.assertFalse(RecallState.objects.exists())
        self.assertFalse(self.concept.exercises.exists())
        self.assertFalse(first.assignments.filter(exercise__isnull=False).exists())
        result = practice.finalize(self.user, second.pk)
        self.assertEqual(result['recall_skips'][0]['reason'], 'concept_deleted')
        self.assertIsNone(RecallReview.objects.get().recall_state_id)
        self.assertTrue(practice.session_data(first)['exercises'])

    def test_independent_concepts_and_database_uniqueness(self):
        first = self.session()
        practice.finalize(self.user, first.pk)
        review = RecallReview.objects.get()
        review.pk = uuid4()
        with transaction.atomic(), self.assertRaises(IntegrityError):
            review.save(force_insert=True)
        other = User.objects.create_user('independent@example.com')
        _, _, _, concept, _ = fixtures(other)
        session = practice.create_session(other, 'concept', concept.pk, 4)
        answer_choice(other, session, False)
        practice.finalize(other, session.pk)
        self.assertEqual(RecallState.objects.count(), 2)
        self.assertNotEqual(RecallState.objects.get(concept=concept).next_review_at, RecallState.objects.get(concept=self.concept).next_review_at)

    def test_history_cannot_be_edited(self):
        practice.finalize(self.user, self.session().pk)
        with self.assertRaises(IntegrityError), transaction.atomic():
            RecallReview.objects.update(rating='easy')
        self.assertEqual(RecallReview.objects.get().rating, 'good')

    def test_old_completed_sessions_are_not_backfilled(self):
        session = self.session()
        original = {'session_id': str(session.pk), 'status': 'completed'}
        ReviewSession.objects.filter(pk=session.pk).update(status='completed', completed_at=timezone.now(), results=original)
        self.assertEqual(practice.finalize(self.user, session.pk), original)
        self.assertFalse(RecallState.objects.exists())

    def test_persisted_step_and_lapse_count(self):
        for rating in ('good', 'good', 'again', 'good'):
            session = practice.create_session(self.user, 'concept', self.concept.pk, 4)
            for row in session.assignments.all():
                if row.snapshot['exercise_type'] == 'flashcard':
                    practice.reveal_or_skip(self.user, session.pk, row.original_exercise_id, reveal=True)
                    practice.submit(self.user, session.pk, row.original_exercise_id, uuid4(), {'rating': rating})
                else:
                    practice.reveal_or_skip(self.user, session.pk, row.original_exercise_id)
            practice.finalize(self.user, session.pk)
        state = RecallState.objects.get()
        self.assertEqual(state.state, 'review')
        self.assertIsNone(state.step)
        self.assertEqual(state.lapse_count, 1)
        self.assertEqual(state.review_count, 4)

    def test_corrupt_version_can_be_repaired_and_completion_retried(self):
        practice.finalize(self.user, self.session().pk)
        session = self.session()
        RecallState.objects.update(scheduler_version='incompatible')
        with self.assertRaises(SchedulingUnavailable):
            practice.finalize(self.user, session.pk)
        self.assertEqual(RecallReview.objects.count(), 1)
        RecallState.objects.update(scheduler_version='fsrs-6.3.4')
        self.assertTrue(practice.finalize(self.user, session.pk)['recall_updates'])

    def test_history_write_failure_rolls_back_state(self):
        session = self.session()
        with patch.object(RecallReview.objects, 'create', side_effect=IntegrityError('history insert failed')):
            with self.assertRaises(SchedulingUnavailable):
                practice.finalize(self.user, session.pk)
        self.assertFalse(RecallState.objects.exists())
        self.assertTrue(practice.finalize(self.user, session.pk)['recall_updates'])

    def test_recall_session_reuses_completion_and_varies_exercises(self):
        practice.finalize(self.user, self.session().pk)
        RecallState.objects.update(next_review_at=timezone.now() - timedelta(seconds=1))
        session, created = create_recall(self.user, uuid4())
        self.assertTrue(created)
        self.assertEqual(session.session_type, 'recall')
        self.assertEqual(session.assignments.count(), 1)
        row = session.assignments.get()
        self.assertNotEqual(row.snapshot['exercise_type'], 'multiple_choice')
        if row.snapshot['exercise_type'] == 'flashcard':
            practice.reveal_or_skip(self.user, session.pk, row.original_exercise_id, reveal=True)
            answer = {'rating': 'good'}
        elif row.snapshot['exercise_type'] == 'fill_in_blank':
            answer = {'text': 'chain'}
        else:
            answer = {'text': ''}  # No provider call.
        practice.submit(self.user, session.pk, row.original_exercise_id, uuid4(), answer)
        self.assertTrue(practice.finalize(self.user, session.pk)['recall_updates'])
        self.assertEqual(RecallState.objects.get().review_count, 2)


class ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user('race-recalls@example.com')
        _, _, _, self.concept, _ = fixtures(self.user)

    def parallel(self, fn):
        def run(index):
            close_old_connections()
            try:
                return fn(index)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, range(2)))

    def test_same_completion(self):
        session = practice.create_session(self.user, 'concept', self.concept.pk, 4)
        answer_choice(self.user, session)
        results = self.parallel(lambda _: practice.finalize(self.user, session.pk))
        self.assertEqual(results[0], results[1])
        self.assertEqual(RecallReview.objects.count(), 1)

    def test_overlapping_first_reviews(self):
        sessions = [practice.create_session(self.user, 'concept', self.concept.pk, 4) for _ in range(2)]
        for session in sessions:
            answer_choice(self.user, session)
        results = self.parallel(lambda i: practice.finalize(self.user, sessions[i].pk))
        self.assertEqual(sum(len(r['recall_updates']) for r in results), 1)
        self.assertEqual(RecallState.objects.count(), 1)
        self.assertEqual(RecallReview.objects.count(), 1)

    def test_creation_retry(self):
        values, _ = schedule(None, 'good', timezone.now() - timedelta(days=1))
        RecallState.objects.create(concept=self.concept, **values, last_rating='good')
        request_id = uuid4()
        results = self.parallel(lambda _: create_recall(self.user, request_id)[0].pk)
        self.assertEqual(results[0], results[1])
        self.assertEqual(ReviewSession.objects.count(), 1)
