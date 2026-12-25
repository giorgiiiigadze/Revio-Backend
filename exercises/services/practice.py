import uuid
from collections import defaultdict, deque
import logging
from datetime import timedelta
from django.conf import settings
from django.db import transaction, IntegrityError
from django.core.exceptions import ValidationError as ModelValidationError
from django.db.models import Exists, F, Max, OuterRef, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError
from ai.exceptions import ProcessingError
from exercises.models import Exercise, ReviewSession, ReviewSessionExercise, ExerciseAttempt
from exercises.serializers import ExerciseSerializer
from exercises.services.evaluation import evaluate, validate_answer, RATINGS
from exercises.types import ALL_TYPES, LEGACY_TYPES
from knowledge.models import Subject, Topic, Concept
from sources.models import SourceMaterial
from users.models import User

logger = logging.getLogger(__name__)


class Conflict(APIException):
    status_code = 409
    default_detail = 'This operation conflicts with the current session or submission.'

class CostLimit(APIException):
    status_code = 429
    default_detail = 'AI evaluation limit reached. Please try later.'


def owned_session(user, pk, lock=False):
    qs = ReviewSession.objects.filter(user=user)
    if lock:
        qs = qs.select_for_update()
    return get_object_or_404(qs, pk=pk)


def compatible_sessions(sessions, allowed_types, *, include_terminal=False):
    if allowed_types == ALL_TYPES:
        return sessions
    unsupported = ReviewSessionExercise.objects.filter(session_id=OuterRef('pk')).exclude(
        snapshot__exercise_type__in=allowed_types)
    supported = Q(~Exists(unsupported))
    if include_terminal:
        supported |= ~Q(status='in_progress')
    return sessions.filter(supported)


def require_compatible_session(session, allowed_types):
    if allowed_types != ALL_TYPES and session.assignments.exclude(snapshot__exercise_type__in=allowed_types).exists():
        raise Conflict('Update Revio to open this saved session.')


def active(session):
    if session.status != 'in_progress':
        raise Conflict('Only an in-progress session accepts this operation.')


def assignment(session, exercise_id):
    return get_object_or_404(session.assignments, original_exercise_id=exercise_id)


def is_usable(exercise):
    """Stored rows can predate the current schema, so check before assigning one."""
    try:
        exercise.clean()
    except (ModelValidationError, ValueError, TypeError, KeyError):
        logger.warning('Skipped invalid stored exercise %s', exercise.pk)
        return False
    return True


@transaction.atomic
def create_session(user, scope_type, scope_id, size, allowed_types=LEGACY_TYPES):
    User.objects.select_for_update().get(pk=user.pk)
    scopes = {
        'source': (SourceMaterial, {'user': user}, 'concept__source_materials'),
        'subject': (Subject, {'user': user}, 'concept__topic__subject'),
        'topic': (Topic, {'subject__user': user}, 'concept__topic'),
        'concept': (Concept, {'topic__subject__user': user}, 'concept'),
    }
    model, ownership, lookup = scopes[scope_type]
    resource = get_object_or_404(model, pk=scope_id, **ownership)
    # Bound selection work independently of a user's entire exercise inventory.
    candidates = (Exercise.objects.filter(**{lookup: resource}, concept__topic__subject__user=user,
                                         exercise_type__in=allowed_types)
                  .select_related('concept').annotate(last_assigned=Max('session_assignments__session__started_at'))
                  .order_by(F('last_assigned').asc(nulls_first=True), 'created_at', 'id')[:settings.PRACTICE_CANDIDATE_LIMIT])
    groups = defaultdict(deque)
    for exercise in candidates:
        groups[exercise.concept_id].append(exercise)
    selected = []
    # Rotate concepts, preferring the least recently assigned exercise and then variety of type.
    used_types = defaultdict(int)
    while groups and len(selected) < size:
        for concept_id in list(groups):
            pool = groups[concept_id]
            item = min(pool, key=lambda e: (e.last_assigned is not None, e.last_assigned, used_types[e.exercise_type]))
            pool.remove(item)
            if is_usable(item):
                used_types[item.exercise_type] += 1
                selected.append(item)
            if not pool:
                del groups[concept_id]
            if len(selected) == size:
                break
    if not selected:
        raise ValidationError('No existing exercises are available for this scope.')
    session = ReviewSession.objects.create(user=user, scope_type=scope_type, scope_id=scope_id)
    assign_exercises(session, selected)
    return session


def assign_exercises(session, selected):
    rows = []
    for position, exercise in enumerate(selected):
        presentation = dict(ExerciseSerializer(exercise).data)
        snapshot = {**presentation, 'id':str(exercise.pk), 'concept_id':str(exercise.concept_id),
                    'correct_answer':exercise.correct_answer, 'explanation':exercise.explanation,
                    'concept':{'title':exercise.concept.title, 'explanation':exercise.concept.explanation}}
        rows.append(ReviewSessionExercise(session=session, exercise=exercise, original_exercise_id=exercise.pk,
                    concept_id_snapshot=exercise.concept_id, snapshot=snapshot, position=position))
    ReviewSessionExercise.objects.bulk_create(rows)


def attempt_data(attempt):
    row = attempt.session_exercise
    result = {'attempt_id':str(attempt.pk), 'submission_id':str(attempt.submission_id),
              'exercise_id':str(row.original_exercise_id), 'submitted_answer':attempt.submitted_answer,
              'evaluation_status':attempt.evaluation_status, 'evaluation_method':attempt.evaluation_method,
              'is_correct':attempt.is_correct, 'score':attempt.score, 'feedback':attempt.feedback,
              'response_time_ms':attempt.response_time_ms, 'created_at':attempt.created_at,
              'evaluated_at':attempt.evaluated_at}
    if attempt.evaluation_status == 'completed':
        result.update(attempt.evaluation)
        result['correct_answer'] = row.snapshot['correct_answer']
        if reference_text := result.pop('reference_text', None):
            result['correct_answer'] = {**result['correct_answer'], 'reference_answer': reference_text}
        result['explanation'] = row.snapshot['explanation']
    return result


def session_data(session):
    rows = list(session.assignments.select_related('attempt'))
    exercises = []
    for row in rows:
        data = {k: row.snapshot[k] for k in ('id','concept_id','exercise_type','question','content','difficulty')}
        data.update(position=row.position, skipped_at=row.skipped_at, revealed_at=row.revealed_at)
        if hasattr(row, 'attempt'):
            data['attempt'] = attempt_data(row.attempt)
        if row.revealed_at:
            data.update(correct_answer=row.snapshot['correct_answer'], explanation=row.snapshot['explanation'])
        exercises.append(data)
    return {'id':str(session.pk), 'scope_type':session.scope_type, 'scope_id':str(session.scope_id) if session.scope_id else None,
            'session_type':session.session_type, 'status':session.status, 'started_at':session.started_at,
            'last_activity_at':session.last_activity_at,
            'has_started':any(r.skipped_at is not None or r.revealed_at is not None or hasattr(r, 'attempt') for r in rows),
            'completed_at':session.completed_at, 'total_exercises':len(rows),
            'answered_exercises':sum(hasattr(r,'attempt') and r.attempt.evaluation_status == 'completed' for r in rows),
            'skipped_exercises':sum(r.skipped_at is not None for r in rows), 'exercises':exercises,
            'results':session.results, **({'selection_skips': session.selection_skips} if session.session_type == 'recall' else {})}


@transaction.atomic
def reveal_or_skip(user, pk, exercise_id, reveal=False):
    session = owned_session(user, pk, lock=True)
    active(session)
    row = assignment(session, exercise_id)
    # A failed evaluation may never succeed, so it must not block the rest of the session.
    failed = hasattr(row, 'attempt') and row.attempt.evaluation_status == 'failed'
    if row.skipped_at or (hasattr(row, 'attempt') and (reveal or not failed)):
        if not reveal and row.skipped_at:
            return {'exercise_id':str(exercise_id), 'skipped':True}
        if not (reveal and row.revealed_at):
            raise Conflict('Exercise has already been resolved or submitted.')
    if reveal:
        if row.snapshot['exercise_type'] != 'flashcard':
            raise ValidationError('Only flashcards can be revealed.')
        if not row.revealed_at:
            row.revealed_at = timezone.now()
            row.save(update_fields=['revealed_at'])
            record_activity(session, row.revealed_at)
        return {'exercise_id':str(exercise_id), 'correct_answer':row.snapshot['correct_answer'],
                'explanation':row.snapshot['explanation'], 'revealed_at':row.revealed_at}
    row.skipped_at = timezone.now()
    row.save(update_fields=['skipped_at'])
    record_activity(session, row.skipped_at)
    return {'exercise_id':str(exercise_id), 'skipped':True}


def record_activity(session, timestamp):
    session.last_activity_at = timestamp
    session.save(update_fields=['last_activity_at'])


def submit(user, pk, exercise_id, submission_id, answer, response_time_ms=None, retry_failed=False):
    token = None
    with transaction.atomic():
        # Consistent lock order: user then session. Durable per-user AI cost accounting.
        User.objects.select_for_update().get(pk=user.pk)
        session = owned_session(user, pk, lock=True)
        row = assignment(session, exercise_id)
        existing = getattr(row, 'attempt', None)
        if existing:
            if (existing.submission_id != submission_id or existing.submitted_answer != answer
                    or existing.response_time_ms != response_time_ms):
                raise Conflict('This exercise already has a different submission.')
            if existing.evaluation_status == 'completed':
                return attempt_data(existing)
        active(session)
        if row.skipped_at:
            raise Conflict('This exercise was skipped.')
        validate_answer(row.snapshot, answer, settings.PRACTICE_MAX_ANSWER_LENGTH)
        kind = row.snapshot['exercise_type']
        if kind == 'flashcard' and not row.revealed_at:
            raise Conflict('Reveal the flashcard before assessing recall.')
        if existing and existing.evaluation_status == 'processing':
            if existing.processing_started_at > timezone.now() - timedelta(seconds=settings.AI_PROCESSING_LEASE_SECONDS):
                return attempt_data(existing)
            existing.evaluation_status = 'failed'
            existing.processing_token = None
            existing.save(update_fields=['evaluation_status','processing_token'])
        if existing and (not retry_failed or existing.evaluation_count >= settings.PRACTICE_MAX_EVALUATION_ATTEMPTS):
            return attempt_data(existing)
        if kind == 'active_recall' and answer['text'].strip():
            recent = ExerciseAttempt.objects.filter(session_exercise__session__user=user,
                       processing_started_at__gte=timezone.now()-timedelta(hours=1), evaluation_method='ai')
            # Counts reservations, including retries, independently of throttle cache.
            from django.db.models import Sum
            if (recent.aggregate(n=Sum('evaluation_count'))['n'] or 0) >= settings.PRACTICE_AI_HOURLY_LIMIT:
                raise CostLimit()
        new_submission = existing is None
        if new_submission:
            try:
                with transaction.atomic():
                    existing = ExerciseAttempt.objects.create(session_exercise=row, submission_id=submission_id,
                        submitted_answer=answer, response_time_ms=response_time_ms,
                        evaluation_method='ai' if kind=='active_recall' else 'self_assessment' if kind=='flashcard' else 'deterministic')
            except IntegrityError:
                raise Conflict('Submission identifier is already in use.') from None
        if kind != 'active_recall' or not answer['text'].strip():
            result = evaluate(row.snapshot, answer)
            finish_attempt(session, existing, result)
            return attempt_data(existing)
        token = uuid.uuid4()
        existing.processing_token = token
        existing.processing_started_at = timezone.now()
        existing.evaluation_status = 'processing'
        existing.evaluation_count += 1
        existing.save()
        if new_submission:
            record_activity(session, existing.created_at)
        attempt_id = existing.pk
        snapshot = row.snapshot
    # No database transaction is open during a provider request.
    try:
        result = evaluate(snapshot, answer)
        with transaction.atomic():
            session = owned_session(user, pk, lock=True)
            attempt = ExerciseAttempt.objects.select_related('session_exercise').get(pk=attempt_id)
            if attempt.processing_token == token:
                finish_attempt(session, attempt, result)
            return attempt_data(attempt)
    except Exception as exc:
        try:
            with transaction.atomic():
                owned_session(user, pk, lock=True)
                ExerciseAttempt.objects.filter(pk=attempt_id, processing_token=token).update(
                    evaluation_status='failed', processing_token=None)
        except Exception as release_error:
            # The lease still releases the attempt if the database is unavailable.
            logger.error('Could not release attempt %s: %s', attempt_id, type(release_error).__name__)
        if isinstance(exc, ProcessingError):
            raise
        logger.error('Evaluation failed for attempt %s: %s', attempt_id, type(exc).__name__)
        raise ProcessingError('Evaluation could not be completed. The answer was preserved.', 503) from None


def finish_attempt(session, attempt, result):
    attempt.evaluation = result
    attempt.score = result['score']
    attempt.is_correct = result['is_correct']
    attempt.feedback = result['feedback']
    attempt.evaluation_status = 'completed'
    attempt.evaluated_at = timezone.now()
    attempt.processing_token = None
    attempt.save()
    record_activity(session, attempt.evaluated_at)


def calculate_results(session):
    rows = list(session.assignments.select_related('attempt'))
    attempts = [r.attempt for r in rows if hasattr(r,'attempt') and r.attempt.evaluation_status=='completed']
    objective = [a for a in attempts if a.evaluation_method != 'self_assessment']
    correct = sum(a.is_correct is True for a in objective)
    partial = sum(a.evaluation.get('assessment')=='partially_correct' for a in objective)
    n = len(objective)
    return {'session_id':str(session.pk), 'status':session.status, 'total_exercises':len(rows),
            'answered_exercises':len(attempts), 'skipped_exercises':sum(r.skipped_at is not None for r in rows),
            'objective_answer_count':n, 'correct_answers':correct, 'partially_correct_answers':partial,
            'incorrect_answers':n-correct-partial,
            'objective_accuracy_percentage':round(correct/n*100,2) if n else None,
            'average_objective_score':round(sum(a.score for a in objective)/n,4) if n else None,
            'flashcard_ratings':{rating:sum(a.submitted_answer.get('rating')==rating for a in attempts if a.evaluation_method=='self_assessment') for rating in RATINGS},
            'duration_seconds':round((session.completed_at-session.started_at).total_seconds(),3),
            'completed_at':session.completed_at.isoformat()}


@transaction.atomic
def finalize(user, pk, abandon=False):
    User.objects.select_for_update().get(pk=user.pk)
    session = owned_session(user, pk, lock=True)
    target = 'abandoned' if abandon else 'completed'
    if session.status == target:
        return session.results
    active(session)
    rows = list(session.assignments.select_related('attempt'))
    if not abandon and any(not r.skipped_at and (not hasattr(r,'attempt') or r.attempt.evaluation_status != 'completed') for r in rows):
        raise Conflict('Resolve all exercises and evaluations before completing the session.')
    if any(hasattr(r,'attempt') and r.attempt.evaluation_status=='processing' and
           r.attempt.processing_started_at > timezone.now()-timedelta(seconds=settings.AI_PROCESSING_LEASE_SECONDS) for r in rows):
        raise Conflict('An evaluation is still processing.')
    # Fence out late workers when abandoning expired evaluations.
    if abandon:
        ExerciseAttempt.objects.filter(session_exercise__session=session, evaluation_status__in=['pending','processing']).update(evaluation_status='failed',processing_token=None)
    session.status = target
    session.completed_at = timezone.now()
    session.last_activity_at = session.completed_at
    session.results = calculate_results(session)
    if not abandon:
        from recalls.services.scheduling import schedule_session, SchedulingUnavailable
        try:
            session.results.update(schedule_session(session, rows))
        except SchedulingUnavailable:
            raise
        except Exception:
            logger.exception('Recall persistence failed for session %s', session.pk)
            raise SchedulingUnavailable() from None
    session.save()
    return session.results
