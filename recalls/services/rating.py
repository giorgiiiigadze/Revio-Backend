"""The lowest eligible rating wins; assessments are never averaged."""
import math
from exercises.types import STRUCTURED_TYPES

ORDER = ('again', 'hard', 'good', 'easy')


def attempt_rating(row):
    attempt = getattr(row, 'attempt', None)
    if row.skipped_at or attempt is None or attempt.evaluation_status != 'completed' or not attempt.evaluated_at:
        return None
    if not isinstance(row.snapshot, dict) or not isinstance(attempt.submitted_answer, dict) or not isinstance(attempt.evaluation, dict):
        return None
    kind = row.snapshot.get('exercise_type')
    if kind == 'flashcard':
        rating = attempt.submitted_answer.get('rating')
        return rating if attempt.evaluation_method == 'self_assessment' and rating in ORDER else None
    if not isinstance(attempt.score, (int, float)) or not math.isfinite(attempt.score) or not 0 <= attempt.score <= 1:
        return None
    if kind in ('multiple_choice', 'fill_in_blank'):
        if (attempt.evaluation_method != 'deterministic' or type(attempt.is_correct) is not bool
                or attempt.score != float(attempt.is_correct)):
            return None
        return 'good' if attempt.is_correct else 'again'
    if kind in STRUCTURED_TYPES and attempt.evaluation_method == 'deterministic':
        assessment = attempt.evaluation.get('assessment')
        if assessment == 'correct' and attempt.is_correct is True and attempt.score == 1:
            return 'good'
        if assessment == 'partially_correct' and attempt.is_correct is False and 0 < attempt.score < 1:
            return 'hard'
        if assessment == 'incorrect' and attempt.is_correct is False and attempt.score == 0:
            return 'again'
    if kind == 'active_recall' and attempt.evaluation_method == 'ai':
        assessment = attempt.evaluation.get('assessment')
        if assessment in ('incorrect', 'irrelevant') and attempt.score == 0:
            return 'again'
        if assessment == 'partially_correct' and 0 < attempt.score < .9:
            return 'hard'
        if assessment == 'correct' and .9 <= attempt.score <= 1:
            return 'good'
    return None


def aggregate(rows):
    evidence = []
    for row in rows:
        rating = attempt_rating(row)
        if rating is None:
            continue
        attempt = row.attempt
        evidence.append({'attempt_id': str(attempt.pk), 'exercise_id': str(row.original_exercise_id),
                         'exercise_type': row.snapshot['exercise_type'], 'rating': rating,
                         'evaluation_method': attempt.evaluation_method, 'score': attempt.score,
                         'is_correct': attempt.is_correct, 'assessment': attempt.evaluation.get('assessment'),
                         'self_assessment': attempt.submitted_answer.get('rating'),
                         'misconceptions': attempt.evaluation.get('misconceptions', []),
                         'evaluated_at': attempt.evaluated_at.isoformat()})
    return (min((e['rating'] for e in evidence), key=ORDER.index), evidence) if evidence else (None, [])
