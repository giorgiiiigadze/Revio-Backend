"""Only this adapter knows FSRS objects. Never invokes an AI provider."""
import math
from datetime import timezone as utc_timezone
from importlib.metadata import version
from django.conf import settings
from django.utils.timezone import is_aware
from fsrs import Card, Rating, Scheduler, State

VERSION = 'fsrs-6.3.4'
SCHEMA_VERSION = 1
STATES = {'learning': State.Learning, 'review': State.Review, 'relearning': State.Relearning}
RATINGS = {'again': Rating.Again, 'hard': Rating.Hard, 'good': Rating.Good, 'easy': Rating.Easy}
FIELDS = ('state', 'step', 'difficulty', 'stability', 'last_reviewed_at', 'next_review_at', 'scheduler_version', 'schema_version')


def snapshot(state):
    return {key: value.isoformat() if hasattr(value, 'isoformat') else value
            for key in FIELDS for value in [getattr(state, key)]}


def schedule(previous, rating, reviewed_at):
    if version('fsrs') != '6.3.4' or rating not in RATINGS or not is_aware(reviewed_at):
        raise ValueError('Unsupported scheduler version, rating, or timestamp.')
    reviewed_at = reviewed_at.astimezone(utc_timezone.utc)
    retention = settings.FSRS_DESIRED_RETENTION
    if not math.isfinite(retention) or not 0 < retention < 1:
        raise ValueError('Invalid desired retention.')
    scheduler = Scheduler(desired_retention=retention, enable_fuzzing=False)
    if previous is None:
        card = Card(card_id=0, due=reviewed_at)
    else:
        if previous.scheduler_version != VERSION or previous.schema_version != SCHEMA_VERSION:
            raise ValueError('Unsupported persisted scheduler version.')
        if (previous.state not in STATES or not math.isfinite(previous.stability) or previous.stability <= 0
                or not math.isfinite(previous.difficulty) or not 1 <= previous.difficulty <= 10
                or not is_aware(previous.last_reviewed_at) or not is_aware(previous.next_review_at)
                or reviewed_at <= previous.last_reviewed_at):
            raise ValueError('Invalid persisted scheduler state or review order.')
        steps = {'learning': scheduler.learning_steps, 'relearning': scheduler.relearning_steps}
        if ((previous.state == 'review' and previous.step is not None)
                or (previous.state != 'review' and (type(previous.step) is not int or not 0 <= previous.step < len(steps[previous.state])))):
            raise ValueError('Invalid learning step.')
        card = Card(card_id=0, state=STATES[previous.state], step=previous.step,
                    stability=previous.stability, difficulty=previous.difficulty,
                    due=previous.next_review_at.astimezone(utc_timezone.utc),
                    last_review=previous.last_reviewed_at.astimezone(utc_timezone.utc))
    updated, _ = scheduler.review_card(card, RATINGS[rating], review_datetime=reviewed_at)
    values = dict(state=updated.state.name.lower(), step=updated.step, stability=updated.stability,
                  difficulty=updated.difficulty, last_reviewed_at=updated.last_review,
                  next_review_at=updated.due, scheduler_version=VERSION, schema_version=SCHEMA_VERSION)
    if updated.due <= reviewed_at or not all(math.isfinite(values[k]) for k in ('difficulty', 'stability')):
        raise ValueError('Invalid scheduler output.')
    return values, scheduler.to_dict()
