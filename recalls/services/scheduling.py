from collections import defaultdict
import logging
from rest_framework.exceptions import APIException
from exercises.types import STRUCTURED_TYPES
from knowledge.models import Concept
from recalls.models import RecallState, RecallReview
from .rating import aggregate
from . import scheduler

logger = logging.getLogger(__name__)


class SchedulingUnavailable(APIException):
    status_code = 503
    default_detail = 'Recall scheduling could not finish. Your answers are saved; retry session completion.'


def schedule_session(session, rows):
    """Caller holds owner/session locks inside the completion transaction."""
    groups = defaultdict(list)
    for row in rows:
        groups[row.concept_id_snapshot].append(row)
    concepts = {c.pk: c for c in Concept.objects.select_for_update().filter(
        pk__in=groups, topic__subject__user_id=session.user_id).order_by('pk')}
    states = {s.concept_id: s for s in RecallState.objects.select_for_update().filter(concept_id__in=concepts).order_by('concept_id')}
    updates, skips = [], []
    for concept_id in sorted(groups):
        reason = None
        rating, evidence = aggregate(groups[concept_id])
        state = states.get(concept_id)
        if concept_id not in concepts:
            reason = 'concept_deleted'
        elif rating is None:
            reason = 'no_eligible_evidence'
        elif state and session.started_at <= state.last_reviewed_at:
            reason = 'stale_session'
        if reason:
            skips.append({'concept_id': str(concept_id), 'reason': reason})
            continue
        previous = scheduler.snapshot(state) if state else None
        try:
            values, config = scheduler.schedule(state, rating, session.completed_at)
        except Exception:
            logger.exception('Recall scheduler failed for session %s', session.pk)
            raise SchedulingUnavailable() from None
        lapse = bool(state and state.state == 'review' and rating == 'again')
        if state is None:
            state = RecallState(concept=concepts[concept_id])
        for key, value in values.items():
            setattr(state, key, value)
        state.review_count += 1
        state.lapse_count += int(lapse)
        state.last_rating = rating
        state.save()
        RecallReview.objects.create(recall_state=state, session=session, concept_id_snapshot=concept_id,
            concept_title=concepts[concept_id].title, rating=rating, reviewed_at=session.completed_at,
            previous_due_at=previous['next_review_at'] if previous else None, next_due_at=state.next_review_at,
            previous_scheduler_state=previous, new_scheduler_state=scheduler.snapshot(state),
            scheduler_version=scheduler.VERSION, scheduler_config=config, evidence=evidence,
            rating_policy_version=2 if any(item['exercise_type'] in STRUCTURED_TYPES for item in evidence) else 1)
        updates.append({'concept_id': str(concept_id), 'concept_title': concepts[concept_id].title,
                        'rating': rating, 'next_review_at': state.next_review_at.isoformat()})
    return {'recall_updates': updates, 'recall_skips': skips}
