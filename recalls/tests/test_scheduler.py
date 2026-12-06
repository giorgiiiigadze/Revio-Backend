from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase, override_settings
from recalls.services.scheduler import schedule, snapshot
from recalls.services.rating import aggregate, attempt_rating

NOW = datetime(2026, 12, 6, 10, tzinfo=timezone.utc)


class SchedulerTests(SimpleTestCase):
    def test_initial_ratings_and_determinism(self):
        for rating in ('again', 'hard', 'good', 'easy'):
            with self.subTest(rating=rating):
                values, config = schedule(None, rating, NOW)
                self.assertEqual((values, config), schedule(None, rating, NOW))
                self.assertGreater(values['next_review_at'], NOW)
                self.assertGreater(values['stability'], 0)
                self.assertEqual(config['desired_retention'], .9)
                self.assertFalse(config['enable_fuzzing'])

    def test_round_trip_and_relearning(self):
        values, _ = schedule(None, 'good', NOW)
        self.assertEqual(values['step'], 1)
        state = SimpleNamespace(**values)
        self.assertEqual(snapshot(state)['last_reviewed_at'], NOW.isoformat())
        values, _ = schedule(state, 'good', values['next_review_at'])
        self.assertEqual(values['state'], 'review')
        values, _ = schedule(SimpleNamespace(**values), 'again', values['next_review_at'])
        self.assertEqual(values['state'], 'relearning')
        values, _ = schedule(SimpleNamespace(**values), 'good', values['next_review_at'])
        self.assertEqual(values['state'], 'review')

    def test_elapsed_time_matters(self):
        values, _ = schedule(None, 'easy', NOW)
        state = SimpleNamespace(**values)
        sooner, _ = schedule(state, 'good', NOW + timedelta(days=5))
        later, _ = schedule(state, 'good', NOW + timedelta(days=30))
        self.assertNotEqual(sooner['stability'], later['stability'])

    def test_retention_configuration(self):
        low, _ = schedule(None, 'easy', NOW)
        with override_settings(FSRS_DESIRED_RETENTION=.99):
            high, config = schedule(None, 'easy', NOW)
        self.assertLess(high['next_review_at'], low['next_review_at'])
        self.assertEqual(config['desired_retention'], .99)
        for retention in (0, 1, float('nan')):
            with override_settings(FSRS_DESIRED_RETENTION=retention), self.assertRaises(ValueError):
                schedule(None, 'good', NOW)

    def test_invalid_state_and_versions(self):
        values, _ = schedule(None, 'good', NOW)
        for change in ({'stability': float('nan')}, {'difficulty': 11}, {'step': None}, {'step': 8},
                       {'state': 'unknown'}, {'scheduler_version': 'future'}, {'schema_version': 2},
                       {'last_reviewed_at': NOW.replace(tzinfo=None)}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                schedule(SimpleNamespace(**(values | change)), 'good', NOW + timedelta(days=1))
        for timestamp in (NOW, NOW - timedelta(days=1)):
            with self.assertRaises(ValueError):
                schedule(SimpleNamespace(**values), 'good', timestamp)
        with self.assertRaises(ValueError):
            schedule(None, 'good', NOW.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            schedule(None, 'invented', NOW)
        with patch('recalls.services.scheduler.version', return_value='7.0'), self.assertRaises(ValueError):
            schedule(None, 'good', NOW)


def row(kind='multiple_choice', **changes):
    attempt = SimpleNamespace(pk='attempt', evaluation_status='completed', evaluated_at=NOW,
        evaluation_method='deterministic', is_correct=True, score=1., submitted_answer={}, evaluation={})
    for key, value in changes.items():
        setattr(attempt, key, value)
    return SimpleNamespace(skipped_at=None, attempt=attempt, snapshot={'exercise_type': kind}, original_exercise_id='exercise')


class RatingTests(SimpleTestCase):
    def test_objective_mapping(self):
        for kind in ('multiple_choice', 'fill_in_blank'):
            self.assertEqual(attempt_rating(row(kind)), 'good')
            self.assertEqual(attempt_rating(row(kind, is_correct=False, score=0)), 'again')

    def test_flashcards_remain_subjective(self):
        for rating in ('again', 'hard', 'good', 'easy'):
            evidence = row('flashcard', evaluation_method='self_assessment', submitted_answer={'rating': rating}, score=None, is_correct=None)
            applied, records = aggregate([evidence])
            self.assertEqual(applied, rating)
            self.assertIsNone(records[0]['score'])
            self.assertIsNone(records[0]['is_correct'])

    def test_active_recall_mapping(self):
        for score, assessment, expected in [(0, 'incorrect', 'again'), (0, 'irrelevant', 'again'),
                (.01, 'partially_correct', 'hard'), (.7, 'partially_correct', 'hard'), (.9, 'correct', 'good'), (1, 'correct', 'good')]:
            self.assertEqual(attempt_rating(row('active_recall', evaluation_method='ai', score=score,
                evaluation={'assessment': assessment})), expected)

    def test_conservative_mixed_evidence(self):
        easy = row('flashcard', evaluation_method='self_assessment', submitted_answer={'rating': 'easy'}, score=None, is_correct=None)
        partial = row('active_recall', evaluation_method='ai', score=.5, evaluation={'assessment': 'partially_correct'})
        self.assertEqual(aggregate([easy, row()])[0], 'good')
        self.assertEqual(aggregate([easy, row(), partial])[0], 'hard')
        self.assertEqual(aggregate([easy, row(), partial, row(is_correct=False, score=0)])[0], 'again')

    def test_ineligible_evidence(self):
        skipped = row()
        skipped.skipped_at = NOW
        missing = row()
        del missing.attempt
        rows = [skipped, missing, row(evaluation_status='failed'), row(evaluation_status='processing'),
                row(evaluated_at=None), row(score=None), row(score=float('nan')),
                row(score=0), row(score=2), row(evaluation=[]), row(submitted_answer=[]),
                row('active_recall', evaluation_method='ai', score=.5, evaluation={'assessment': 'correct'})]
        self.assertEqual(aggregate(rows), (None, []))
