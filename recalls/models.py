import uuid
from django.db import models


class RecallState(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    concept = models.OneToOneField('knowledge.Concept', on_delete=models.CASCADE, related_name='recall_state')
    state = models.CharField(max_length=10)
    step = models.PositiveSmallIntegerField(null=True)
    difficulty = models.FloatField()
    stability = models.FloatField()
    last_reviewed_at = models.DateTimeField()
    next_review_at = models.DateTimeField(db_index=True)
    review_count = models.PositiveIntegerField(default=0)
    lapse_count = models.PositiveIntegerField(default=0)
    last_rating = models.CharField(max_length=5)
    scheduler_version = models.CharField(max_length=40)
    schema_version = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(state__in=['learning', 'review', 'relearning']), name='recall_valid_state'),
            models.CheckConstraint(condition=models.Q(last_rating__in=['again', 'hard', 'good', 'easy']), name='recall_valid_rating'),
            models.CheckConstraint(condition=models.Q(stability__gt=0), name='recall_positive_stability'),
            models.CheckConstraint(condition=models.Q(difficulty__gte=1, difficulty__lte=10), name='recall_difficulty_range'),
            models.CheckConstraint(condition=(models.Q(state='review', step__isnull=True) | models.Q(state__in=['learning', 'relearning'], step__isnull=False)), name='recall_valid_step'),
        ]


class RecallReview(models.Model):
    """Append-only application history; snapshots survive content deletion."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recall_state = models.ForeignKey(RecallState, null=True, on_delete=models.SET_NULL, related_name='reviews')
    session = models.ForeignKey('exercises.ReviewSession', on_delete=models.CASCADE, related_name='recall_reviews')
    concept_id_snapshot = models.UUIDField(db_index=True)
    concept_title = models.CharField(max_length=255)
    rating = models.CharField(max_length=5)
    reviewed_at = models.DateTimeField(db_index=True)
    previous_due_at = models.DateTimeField(null=True)
    next_due_at = models.DateTimeField()
    previous_scheduler_state = models.JSONField(null=True)
    new_scheduler_state = models.JSONField()
    scheduler_version = models.CharField(max_length=40)
    scheduler_config = models.JSONField()
    rating_policy_version = models.PositiveSmallIntegerField(default=1)
    evidence = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-reviewed_at', '-id']
        constraints = [
            models.UniqueConstraint(fields=['session', 'concept_id_snapshot'], name='recall_unique_session_concept'),
            models.CheckConstraint(condition=models.Q(rating__in=['again', 'hard', 'good', 'easy']), name='recall_review_valid_rating'),
        ]
        indexes = [models.Index(fields=['concept_id_snapshot', '-reviewed_at'])]
