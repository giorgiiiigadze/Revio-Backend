import uuid
from django.db import models
from exercises.validators import exercise_key, validate_exercise
from exercises.types import ALL_TYPES

class Exercise(models.Model):
    class Type(models.TextChoices):
        MULTIPLE_CHOICE = 'multiple_choice', 'Multiple choice'
        FLASHCARD = 'flashcard', 'Flashcard'
        FILL_IN_BLANK = 'fill_in_blank', 'Fill in the blank'
        ACTIVE_RECALL = 'active_recall', 'Active recall'
        MATCHING = 'matching', 'Matching'
        ORDERING = 'ordering', 'Put in order'
        SELECT_ALL = 'select_all', 'Select all that apply'
        MULTI_BLANK = 'multi_blank', 'Multiple blanks'
    class Difficulty(models.TextChoices):
        EASY = 'easy', 'Easy'
        MEDIUM = 'medium', 'Medium'
        HARD = 'hard', 'Hard'
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    concept = models.ForeignKey('knowledge.Concept', on_delete=models.CASCADE, related_name='exercises')
    exercise_type = models.CharField(max_length=20, choices=Type.choices)
    question = models.TextField()
    question_hash = models.CharField(max_length=64, editable=False)
    content = models.JSONField(default=dict)
    correct_answer = models.JSONField()
    explanation = models.TextField()
    difficulty = models.CharField(max_length=6, choices=Difficulty.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        ordering = ['created_at', 'id']
        indexes = [models.Index(fields=['concept', 'exercise_type', 'difficulty'])]
        constraints = [
            models.UniqueConstraint(fields=['concept', 'question_hash'], name='exercise_unique_question'),
            models.CheckConstraint(condition=models.Q(exercise_type__in=ALL_TYPES), name='exercise_valid_type'),
            models.CheckConstraint(condition=models.Q(difficulty__in=['easy','medium','hard']), name='exercise_valid_difficulty'),
        ]
    def clean(self):
        super().clean()
        validate_exercise({k: getattr(self,k) for k in ('exercise_type','question','content','correct_answer','explanation','difficulty')})
        self.question_hash = exercise_key(self.exercise_type, self.question, self.content)
    def save(self, *args, **kwargs):
        self.clean()
        if kwargs.get('update_fields') is not None and {'question', 'content', 'exercise_type'} & set(kwargs['update_fields']):
            kwargs['update_fields'] = set(kwargs['update_fields']) | {'question_hash'}
        return super().save(*args, **kwargs)


class ReviewSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='review_sessions')
    # Retain scope identity even when the original content is deleted.
    scope_type = models.CharField(max_length=10)
    scope_id = models.UUIDField(null=True)
    session_type = models.CharField(max_length=20, default='practice')
    status = models.CharField(max_length=12, default='in_progress')
    started_at = models.DateTimeField(auto_now_add=True)
    last_activity_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    results = models.JSONField(default=dict)
    recall_request_id = models.UUIDField(null=True)
    recall_request = models.JSONField(default=dict)
    selection_skips = models.JSONField(default=list)
    exercises = models.ManyToManyField(Exercise, through='ReviewSessionExercise')

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['user', 'status', '-created_at'])]
        constraints = [
            models.CheckConstraint(condition=models.Q(status__in=['in_progress', 'completed', 'abandoned']), name='review_valid_status'),
            models.CheckConstraint(condition=models.Q(scope_type__in=['source','subject','topic','concept','all']), name='review_valid_scope'),
            models.CheckConstraint(condition=models.Q(session_type__in=['practice','recall']), name='review_valid_type'),
            models.CheckConstraint(condition=(models.Q(scope_type='all', scope_id__isnull=True, session_type='recall') | (models.Q(scope_type__in=['source','subject','topic','concept'], scope_id__isnull=False))), name='review_scope_identity'),
            models.UniqueConstraint(fields=['user', 'recall_request_id'], name='review_unique_recall_request'),
            models.CheckConstraint(condition=(models.Q(status='in_progress', completed_at__isnull=True) | models.Q(status__in=['completed','abandoned'], completed_at__isnull=False)), name='review_terminal_timestamp'),
        ]


class ReviewSessionExercise(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(ReviewSession, on_delete=models.CASCADE, related_name='assignments')
    exercise = models.ForeignKey(Exercise, on_delete=models.SET_NULL, null=True, related_name='session_assignments')
    # Original IDs plus immutable, private snapshot preserve history across deletion.
    original_exercise_id = models.UUIDField()
    concept_id_snapshot = models.UUIDField(db_index=True)
    snapshot = models.JSONField()
    position = models.PositiveIntegerField()
    revealed_at = models.DateTimeField(null=True)
    skipped_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ['position']
        constraints = [
            models.UniqueConstraint(fields=['session','position'], name='review_unique_position'),
            models.UniqueConstraint(fields=['session','original_exercise_id'], name='review_unique_exercise'),
        ]


class ExerciseAttempt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session_exercise = models.OneToOneField(ReviewSessionExercise, on_delete=models.CASCADE, related_name='attempt')
    submission_id = models.UUIDField(unique=True)
    submitted_answer = models.JSONField()
    is_correct = models.BooleanField(null=True)
    score = models.FloatField(null=True)
    feedback = models.TextField(blank=True)
    evaluation_method = models.CharField(max_length=20)
    evaluation_status = models.CharField(max_length=12, default='pending')
    evaluation = models.JSONField(default=dict)
    response_time_ms = models.PositiveIntegerField(null=True)
    processing_token = models.UUIDField(null=True)
    processing_started_at = models.DateTimeField(null=True)
    evaluation_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    evaluated_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=['evaluation_status', 'processing_started_at'])]
        constraints = [
            models.CheckConstraint(condition=models.Q(score__isnull=True) | models.Q(score__gte=0,score__lte=1), name='attempt_score_range'),
            models.CheckConstraint(condition=models.Q(evaluation_status__in=['pending','processing','completed','failed']), name='attempt_valid_status'),
            models.CheckConstraint(condition=models.Q(evaluation_method__in=['deterministic','ai','self_assessment']), name='attempt_valid_method'),
            models.CheckConstraint(condition=~models.Q(evaluation_method='self_assessment') | models.Q(score__isnull=True,is_correct__isnull=True), name='attempt_subjective_no_score'),
        ]
