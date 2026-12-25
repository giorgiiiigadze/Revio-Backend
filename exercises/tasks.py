"""Add the additional exercise formats after a source is ready to practice."""
import logging

from celery import shared_task
from django.conf import settings
from django.http import Http404
from django.utils import timezone
from kombu.exceptions import OperationalError

from ai.exceptions import ProcessingError
from exercises.services.generation import generate_for_source
from exercises.types import ALL_TYPES, supported_types
from sources.models import SourceMaterial

logger = logging.getLogger(__name__)

# Conflicts cost nothing, so wait them out. Failures can repeat paid requests.
MAX_CONFLICTS = 60
MAX_FAILURES = 2
RETRY_SECONDS = 60


def queue_additional_exercises(request, source_id):
    """Queue the extra formats for clients that can show them. Never fails the request."""
    if (not settings.STRUCTURED_EXERCISES_ENABLED or not settings.CELERY_BROKER_URL
            or supported_types(request) != ALL_TYPES):
        return
    waiting = SourceMaterial.objects.filter(pk=source_id, exercise_status='completed', structured_exercises_checked=False)
    if not waiting.update(structured_exercises_queued_at=timezone.now()):
        return
    try:
        generate_additional_exercises.apply_async(args=[str(source_id)], retry=False)
    except OperationalError:
        # The learner can still use Generate more exercises.
        logger.error('Could not queue additional exercises for source %s', source_id)
        waiting.update(structured_exercises_queued_at=None)


@shared_task(bind=True, max_retries=None)
def generate_additional_exercises(self, source_id, conflicts=0, failures=0):
    source = SourceMaterial.objects.select_related('user').filter(pk=source_id, user__is_active=True).first()
    if source is None or source.structured_exercises_checked or not settings.STRUCTURED_EXERCISES_ENABLED:
        return
    try:
        generate_for_source(source.pk, source.user, structured=True)
    except Http404:
        return
    except ProcessingError as exc:
        if exc.status_code == 409:
            conflicts += 1
            countdown = RETRY_SECONDS
        else:
            failures += 1
            countdown = RETRY_SECONDS * 2 ** failures
        retrying = conflicts <= MAX_CONFLICTS and failures <= MAX_FAILURES
        SourceMaterial.objects.filter(pk=source_id).update(
            structured_exercises_queued_at=timezone.now() if retrying else None)
        if not retrying:
            logger.warning('Gave up adding exercises for source %s: status=%s', source_id, exc.status_code)
            return
        raise self.retry(args=[source_id, conflicts, failures], countdown=countdown)
