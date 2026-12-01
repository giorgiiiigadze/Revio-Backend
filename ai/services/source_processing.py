import json
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from pydantic import ValidationError

from ai.exceptions import GenerationError, ProcessingError
from ai.schemas import GeneratedKnowledge
from ai.services import llm
from ai.services.knowledge_generation import candidates_for, persist
from sources.models import SourceMaterial


def process_source(source_id, user):
    token = uuid4()
    now = timezone.now()
    with transaction.atomic():
        source = SourceMaterial.objects.select_for_update().get(pk=source_id, user=user)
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
        source.status = "processing"
        source.error_message = ""
        source.processing_token = token
        source.processing_started_at = now
        source.save(update_fields=["status", "error_message", "processing_token", "processing_started_at", "updated_at"])
    try:
        candidates = candidates_for(user, source.raw_text)
        result = llm.generate(source.source_type, source.raw_text, candidates)
        # Revalidate even injected providers; no persistence before full validation.
        generated = GeneratedKnowledge.model_validate_json(
            result.model_dump_json() if isinstance(result, GeneratedKnowledge) else json.dumps(result))
        if not generated.subjects:
            raise GenerationError("No meaningful educational information was found.")
        with transaction.atomic():
            # Serialize all library writes for this user, including different sources.
            get_user_model().objects.select_for_update().get(pk=user.pk)
            source = SourceMaterial.objects.select_for_update().get(pk=source_id, user=user)
            if source.processing_token != token or source.status != "processing":
                raise ProcessingError("Processing attempt was superseded. Please refresh.", 409)
            summary = persist(user, source, generated, candidates)
            if not source.title.strip():
                source.title = generated.title
            source.status = "completed"
            source.error_message = ""
            source.processing_result = summary
            source.processing_token = None
            source.processing_started_at = None
            source.save()
        return {"source_id": str(source.pk), "status": "completed", "result": summary}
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
