import json
import re
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from pydantic import ValidationError

from ai.exceptions import GenerationError, ProcessingError
from ai.schemas import GeneratedKnowledge
from ai.services import llm
from ai.services.knowledge_generation import candidates_for, persist
from sources.models import SourceMaterial


LEARNING_REQUEST = re.compile(
    r'\A\s*(?:please\s+)?(?:teach me|help me learn|explain to me|walk me through)\s+\S',
    re.IGNORECASE,
)


def finish_with_exercises(source_id, user):
    """Generate exercises, leaving the source retryable if generation cannot start."""
    from exercises.services.generation import generate_for_source
    try:
        generate_for_source(source_id, user)
    except ProcessingError as exc:
        # A claimed attempt records its own outcome. Only an unclaimed source still
        # matches here, for example when another source was already generating.
        SourceMaterial.objects.filter(
            pk=source_id, user=user, knowledge_generated=True, status="processing",
            exercise_status="pending", exercise_token__isnull=True,
        ).update(status="failed", exercise_status="failed", error_message=str(exc), updated_at=timezone.now())
        raise


def process_source(source_id, user):
    existing = get_object_or_404(SourceMaterial, pk=source_id, user=user)
    if existing.knowledge_generated:
        if existing.exercise_status != 'completed':
            finish_with_exercises(source_id, user)
        return {'source_id': str(existing.pk), 'status': 'completed', 'result': existing.processing_result}
    token = uuid4()
    now = timezone.now()
    with transaction.atomic():
        source = get_object_or_404(SourceMaterial.objects.select_for_update(), pk=source_id, user=user)
        # The initial read may precede another worker's knowledge commit.
        if source.knowledge_generated:
            raise ProcessingError('Knowledge is ready. Retry to resume exercises.', 409)
        if source.source_type not in ("text", "prompt"):
            raise ProcessingError("This source type is not supported for AI processing.", 400)
        if source.status == "completed":
            return {"source_id": str(source.pk), "status": "completed", "result": source.processing_result}
        if source.status == "processing" and source.processing_started_at and (
            now - source.processing_started_at < timedelta(seconds=settings.AI_PROCESSING_LEASE_SECONDS)
        ):
            raise ProcessingError("This source is already processing.", 409)
        if not source.raw_text.strip() or len(source.raw_text) > settings.AI_MAX_SOURCE_LENGTH:
            raise ProcessingError("Source text is empty or exceeds the supported length.", 400)
        if source.source_type == SourceMaterial.SourceType.TEXT and LEARNING_REQUEST.match(source.raw_text):
            source.source_type = SourceMaterial.SourceType.PROMPT
        source.status = "processing"
        source.error_message = ""
        source.processing_token = token
        source.processing_started_at = now
        source.save(update_fields=["source_type", "status", "error_message", "processing_token", "processing_started_at", "updated_at"])
    try:
        candidates = candidates_for(user, source.raw_text)
        result = llm.generate(source.source_type, source.raw_text, candidates)
        # Revalidate even injected providers; no persistence before full validation.
        generated = GeneratedKnowledge.model_validate_json(
            result.model_dump_json() if isinstance(result, GeneratedKnowledge) else json.dumps(result))
        if not generated.subjects:
            # One bounded recheck without library candidates: an empty model
            # response is not evidence that the user's material is worthless.
            candidates = {'subjects': [], 'topics': [], 'concepts': []}
            # The lease is budgeted for one provider request, so renew it for the second.
            renewed = SourceMaterial.objects.filter(
                pk=source_id, user=user, processing_token=token, status="processing",
            ).update(processing_started_at=timezone.now())
            if not renewed:
                raise ProcessingError("Processing attempt was superseded. Please refresh.", 409)
            result = llm.generate(source.source_type, source.raw_text, candidates)
            generated = GeneratedKnowledge.model_validate_json(
                result.model_dump_json() if isinstance(result, GeneratedKnowledge) else json.dumps(result))
            if not generated.subjects:
                raise GenerationError("AI could not extract knowledge from this source. Please retry or revise the material.", 502)
        with transaction.atomic():
            # Serialize all library writes for this user, including different sources.
            get_user_model().objects.select_for_update().get(pk=user.pk)
            source = get_object_or_404(SourceMaterial.objects.select_for_update(), pk=source_id, user=user)
            if source.processing_token != token or source.status != "processing":
                raise ProcessingError("Processing attempt was superseded. Please refresh.", 409)
            summary = persist(user, source, generated, candidates)
            if not source.title.strip():
                source.title = generated.title
            source.status = "processing"
            source.knowledge_generated = True
            source.error_message = ""
            source.processing_result = summary
            source.processing_token = None
            source.processing_started_at = None
            source.save()
        finish_with_exercises(source_id, user)
        return {"source_id": str(source.pk), "status": "completed", "result": summary}
    except Http404:
        # Deletion may race with the provider call; there is no source left to update.
        raise
    except Exception as exc:
        if isinstance(exc, ProcessingError):
            error = exc
        elif isinstance(exc, ValidationError):
            error = GenerationError("AI returned an invalid response. Please retry.", 502)
        else:
            error = ProcessingError("Processing failed. Please retry later.", 503)
        SourceMaterial.objects.filter(pk=source_id, user=user, processing_token=token, status="processing").update(
            status="failed", error_message=str(error), processing_token=None,
            processing_started_at=None, updated_at=timezone.now())
        raise error from None
