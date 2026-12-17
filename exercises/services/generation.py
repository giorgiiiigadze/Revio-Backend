import json
from collections import Counter
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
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


def generate_for_source(source_id, user):
    token = uuid4()
    with transaction.atomic():
        # Same lock order as knowledge persistence; serializes claims across sources.
        get_user_model().objects.select_for_update().get(pk=user.pk)
        source = get_object_or_404(SourceMaterial.objects.select_for_update(), pk=source_id, user=user)
        if not source.knowledge_generated:
            raise ProcessingError('Generate knowledge before exercises.', 409)
        active = SourceMaterial.objects.filter(user=user, exercise_status='processing',
            exercise_started_at__gt=timezone.now() - timedelta(seconds=settings.AI_PROCESSING_LEASE_SECONDS))
        if active.exists():
            raise ProcessingError('Exercise generation is already processing.', 409)
        # Fence expired workers even when the next request is for another source.
        SourceMaterial.objects.filter(user=user, exercise_status='processing').update(
            exercise_status='failed', status='failed', exercise_token=None,
            exercise_started_at=None, error_message='Exercise generation expired. Please retry.')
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
            missing = {kind: max(0, settings.EXERCISES_PER_TYPE - counts[kind]) for kind in settings.EXERCISE_TYPES}
            missing = {k:v for k,v in missing.items() if v}
            if missing:
                pending.append({'concept_id': str(concept.pk), 'subject': concept.topic.subject.title,
                    'topic': concept.topic.title, 'title': concept.title, 'explanation': concept.explanation,
                    'source_type': source.source_type, 'source_context': context_for(concept, source),
                    'requested_types': missing, 'requested_count': sum(missing.values()),
                    'existing_questions': [e.question for e in existing][:16]})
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
                if Counter(e.exercise_type for e in row.exercises) != Counter(expected[row.concept_id]['requested_types']):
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
        updated = SourceMaterial.objects.filter(pk=source_id, exercise_token=token).update(
            exercise_status='completed', status='completed', exercise_token=None, exercise_started_at=None,
            error_message='', updated_at=timezone.now())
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
        SourceMaterial.objects.filter(pk=source_id, exercise_token=token).update(
            exercise_status='failed', status='failed', exercise_token=None, exercise_started_at=None,
            error_message=str(error), updated_at=timezone.now())
        raise error from None
