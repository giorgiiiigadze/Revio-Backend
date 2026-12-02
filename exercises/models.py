import uuid
from django.db import models
from exercises.validators import exercise_key, validate_exercise

class Exercise(models.Model):
    class Type(models.TextChoices):
        MULTIPLE_CHOICE = 'multiple_choice', 'Multiple choice'
        FLASHCARD = 'flashcard', 'Flashcard'
        FILL_IN_BLANK = 'fill_in_blank', 'Fill in the blank'
        ACTIVE_RECALL = 'active_recall', 'Active recall'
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
            models.CheckConstraint(condition=models.Q(exercise_type__in=['multiple_choice','flashcard','fill_in_blank','active_recall']), name='exercise_valid_type'),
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
