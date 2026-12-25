import json
from collections import Counter
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from pydantic import ValidationError as SchemaValidationError

from ai.exceptions import GenerationError, ProcessingError
from ai.exercise_schemas import GeneratedExercises
from ai.services import llm
from ai.services.knowledge_generation import terms
from ai.services.source_evidence import source_passages
from exercises.models import Exercise
from exercises.types import STRUCTURED_TYPES
from exercises.validators import exercise_key, validate_generated_presentation
from sources.models import SourceMaterial


def context_for(concept, source):
    """Bounded, relevant source excerpts; no additional model or database calls."""
    if source.source_type != 'text':
        return ''
    title_terms = terms(concept.title)
    concept_terms = terms(concept.explanation) | title_terms
    ranked = []
    for index, passage in enumerate(source_passages(source.raw_text).values()):
        passage_terms = terms(passage)
        score = 2 * len(title_terms & passage_terms) + len(concept_terms & passage_terms)
        if score:
            ranked.append((score, index, passage))
    selected = sorted(ranked, key=lambda row: (-row[0], row[1]))[:3]
    # Preserve source order for readable context and bound the total per concept.
    return '\n'.join(row[2] for row in sorted(selected, key=lambda row: row[1]))[:4000]


def generate_for_source(source_id, user, *, structured=False):
    token = uuid4()
    with transaction.atomic():
        # Same lock order as knowledge persistence; serializes claims across sources.
        get_user_model().objects.select_for_update().get(pk=user.pk)
        source = get_object_or_404(SourceMaterial.objects.select_for_update(), pk=source_id, user=user)
        if not source.knowledge_generated:
            raise ProcessingError('Generate knowledge before exercises.', 409)
        if structured and source.exercise_status != 'completed':
            raise ProcessingError('Finish generating the original exercises first.', 409)
        if structured and source.structured_exercises_checked:
            return {'source_id': str(source.pk), 'status': 'completed', 'exercises_created': 0}
        # Additional formats give way to the exercises a learner is waiting for. Clearing
        # their token below stops that attempt; its saved batches stay and it can resume.
        running = Q(exercise_status='processing')
        if structured:
            running |= Q(exercise_token__isnull=False)
        active = SourceMaterial.objects.filter(running, user=user,
            exercise_started_at__gt=timezone.now() - timedelta(seconds=settings.AI_PROCESSING_LEASE_SECONDS))
        if active.exists():
            raise ProcessingError('Exercise generation is already processing.', 409)
        # Fence expired workers even when the next request is for another source.
        SourceMaterial.objects.filter(user=user, exercise_status='processing').update(
            exercise_status='failed', status='failed', exercise_token=None,
            exercise_started_at=None, error_message='Exercise generation expired. Please retry.')
        SourceMaterial.objects.filter(user=user, exercise_status='completed', exercise_token__isnull=False).update(
            exercise_token=None, exercise_started_at=None)
        if not structured:
            source.exercise_status = 'processing'
            source.status = 'processing'
        source.exercise_token = token
        source.exercise_started_at = timezone.now()
        source.save()
    created = 0
    try:
        concepts = list(source.concepts.filter(topic__subject__user=user).select_related('topic__subject').order_by('id'))
        if len(concepts) > 60:
            raise GenerationError('Too many concepts for this source.', 422)
        pending = []
        for concept in concepts:
            existing = list(concept.exercises.all())
            counts = Counter(e.exercise_type for e in existing)
            missing = {} if structured else {
                kind: settings.EXERCISES_PER_TYPE - counts[kind]
                for kind in settings.EXERCISE_TYPES if counts[kind] < settings.EXERCISES_PER_TYPE
            }
            optional = [kind for kind in STRUCTURED_TYPES if not counts[kind]] if structured else []
            if missing or optional:
                pending.append({'concept_id': str(concept.pk), 'subject': concept.topic.subject.title,
                    'topic': concept.topic.title, 'title': concept.title, 'explanation': concept.explanation,
                    'source_type': source.source_type, 'source_context': context_for(concept, source),
                    'requested_types': missing, 'requested_count': sum(missing.values()),
                    'existing_questions': [e.question for e in existing][:16]})
                if optional:
                    pending[-1]['optional_types'] = optional
        # Each batch renews the lease; responses are fenced before writes.
        for start in range(0, len(pending), settings.EXERCISE_BATCH_SIZE):
            batch = pending[start:start + settings.EXERCISE_BATCH_SIZE]
            updated = SourceMaterial.objects.filter(pk=source_id, exercise_token=token).update(exercise_started_at=timezone.now())
            if not updated:
                raise ProcessingError('Exercise attempt was superseded.', 409)
            result = llm.generate_exercises(batch)
            parsed = GeneratedExercises.model_validate_json(result.model_dump_json() if isinstance(result, GeneratedExercises) else json.dumps(result))
            expected = {row['concept_id']: row for row in batch}
            if len(parsed.concepts) != len(expected) or {r.concept_id for r in parsed.concepts} != set(expected):
                raise GenerationError('AI returned invalid concept references.', 502)
            records = []
            for row in parsed.concepts:
                request = expected[row.concept_id]
                counts = Counter(e.exercise_type for e in row.exercises)
                if structured:
                    valid = set(counts) <= set(request['optional_types']) and all(count == 1 for count in counts.values())
                else:
                    valid = counts == Counter(request['requested_types'])
                if not valid:
                    raise GenerationError('AI returned incomplete exercise types.', 502)
                hashes = set()
                for data in row.exercises:
                    validate_generated_presentation(data.model_dump())
                    key = exercise_key(data.exercise_type, data.question, data.content.model_dump())
                    if key in hashes or Exercise.objects.filter(concept_id=row.concept_id, question_hash=key).exists():
                        raise GenerationError('AI returned duplicate exercises.', 502)
                    hashes.add(key)
                    exercise = Exercise(concept_id=row.concept_id, **data.model_dump())
                    exercise.clean()
                    records.append(exercise)
            with transaction.atomic():
                get_user_model().objects.select_for_update().get(pk=user.pk)
                current = get_object_or_404(SourceMaterial.objects.select_for_update(), pk=source_id, user=user)
                if current.exercise_token != token:
                    raise ProcessingError('Exercise attempt was superseded.', 409)
                # A concept may have been deleted while the provider was running.
                concept_ids = {exercise.concept_id for exercise in records}
                linked_ids = {
                    str(pk) for pk in current.concepts.filter(pk__in=concept_ids).values_list('pk', flat=True)
                }
                records = [exercise for exercise in records if exercise.concept_id in linked_ids]
                Exercise.objects.bulk_create(records)
                created += len(records)
        updates = dict(exercise_token=None, exercise_started_at=None, updated_at=timezone.now())
        if structured:
            updates.update(structured_exercises_checked=True, structured_exercises_queued_at=None)
        else:
            updates.update(exercise_status='completed', status='completed', error_message='')
        updated = SourceMaterial.objects.filter(pk=source_id, exercise_token=token).update(**updates)
        if not updated:
            raise ProcessingError('Exercise attempt was superseded.', 409)
        return {'source_id': str(source_id), 'status': 'completed', 'exercises_created': created}
    except Http404:
        raise
    except Exception as exc:
        if isinstance(exc, ProcessingError):
            error = exc
        elif isinstance(exc, (ValidationError, SchemaValidationError)):
            error = GenerationError('AI returned invalid exercise data. Please retry.', 502)
        else:
            error = GenerationError('Exercise generation failed. Please retry.', 503)
        updates = dict(exercise_token=None, exercise_started_at=None, updated_at=timezone.now())
        if not structured:
            updates.update(exercise_status='failed', status='failed', error_message=str(error))
        SourceMaterial.objects.filter(pk=source_id, exercise_token=token).update(**updates)
        raise error from None
