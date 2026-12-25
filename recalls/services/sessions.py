from collections import defaultdict
from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Max, Q, Window
from django.db.models.functions import RowNumber
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from django.core.exceptions import ValidationError as ModelValidationError
from exercises.models import Exercise, ReviewSession
from exercises.services.practice import assign_exercises, Conflict, require_compatible_session
from exercises.types import LEGACY_TYPES
from knowledge.models import Subject, Concept
from recalls.models import RecallState
from users.models import User


@transaction.atomic
def create_recall(user, request_id, scope_type='all', scope_id=None, size=None, allowed_types=LEGACY_TYPES):
    size = settings.PRACTICE_DEFAULT_SIZE if size is None else size
    if scope_type not in ('all', 'subject', 'concept') or not 1 <= size <= settings.PRACTICE_MAX_SIZE:
        raise ValidationError('Invalid recall scope or size.')
    User.objects.select_for_update().get(pk=user.pk)
    request = {'scope_type': scope_type, 'scope_id': str(scope_id) if scope_id else None, 'size': size}
    existing = ReviewSession.objects.filter(user=user, recall_request_id=request_id).first()
    if existing:
        if existing.recall_request != request:
            raise Conflict('Request identifier was already used with different parameters.')
        require_compatible_session(existing, allowed_types)
        return existing, False
    states = RecallState.objects.filter(concept__topic__subject__user=user, next_review_at__lte=timezone.now())
    if scope_type == 'subject':
        get_object_or_404(Subject, pk=scope_id, user=user)
        states = states.filter(concept__topic__subject_id=scope_id)
    elif scope_type == 'concept':
        get_object_or_404(Concept, pk=scope_id, topic__subject__user=user)
        states = states.filter(concept_id=scope_id)
    elif scope_id is not None:
        raise ValidationError('General recall sessions do not accept scope_id.')
    # Work is bounded even when a large inventory lacks usable exercises.
    concept_ids = list(states.order_by('next_review_at', 'concept_id').values_list('concept_id', flat=True)[:settings.PRACTICE_CANDIDATE_LIMIT])
    exercises = Exercise.objects.filter(concept_id__in=concept_ids, exercise_type__in=allowed_types).select_related('concept').annotate(
        last_assigned=Max('session_assignments__session__started_at'),
        assignment_count=Count('session_assignments'),
        evaluated_count=Count('session_assignments__attempt', filter=Q(session_assignments__attempt__evaluation_status='completed')),
    ).annotate(candidate_rank=Window(expression=RowNumber(), partition_by=[F('concept_id')],
        order_by=[F('last_assigned').asc(nulls_first=True), F('assignment_count').asc(), F('evaluated_count').asc(), F('id').asc()])
    ).filter(candidate_rank__lte=len(allowed_types))
    groups = defaultdict(list)
    for exercise in exercises:
        try:
            exercise.clean()
        except (ModelValidationError, ValueError, TypeError, KeyError):
            continue
        groups[exercise.concept_id].append(exercise)
    selected, skips, types = [], [], defaultdict(int)
    for concept_id in concept_ids:
        if len(selected) >= size:
            break
        pool = groups[concept_id]
        if not pool:
            skips.append({'concept_id': str(concept_id), 'reason': 'no_usable_exercises'})
            continue
        exercise = min(pool, key=lambda e: (e.last_assigned is not None, e.last_assigned,
                                            e.assignment_count, e.evaluated_count, types[e.exercise_type], str(e.pk)))
        types[exercise.exercise_type] += 1
        selected.append(exercise)
    if not selected:
        raise ValidationError({'detail': 'No due concepts with usable exercises are available.', 'selection_skips': skips})
    session = ReviewSession.objects.create(user=user, scope_type=scope_type, scope_id=scope_id,
        session_type='recall', recall_request_id=request_id, recall_request=request, selection_skips=skips)
    assign_exercises(session, selected)
    return session, True
