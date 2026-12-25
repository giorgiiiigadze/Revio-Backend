from hashlib import sha256
import logging

from django.core.exceptions import ValidationError as ModelValidationError
from rest_framework import serializers
from exercises.models import Exercise
from exercises.services.answer_text import format_correct_answer
from exercises.validators import validate_exercise

logger = logging.getLogger(__name__)


class UsableExerciseList(serializers.ListSerializer):
    """Leave out stored exercises that no longer validate instead of failing the page."""

    def to_representation(self, data):
        rows = []
        for exercise in data.all() if hasattr(data, 'all') else data:
            try:
                rows.append(self.child.to_representation(exercise))
            except ModelValidationError:
                logger.warning('Skipped invalid stored exercise %s', exercise.pk)
        return rows


class ExerciseSerializer(serializers.ModelSerializer):
    class Meta:
        list_serializer_class = UsableExerciseList
        model = Exercise
        fields = ('id', 'concept_id', 'exercise_type', 'question', 'content', 'difficulty')
        read_only_fields = fields

    def to_representation(self, instance):
        # Revalidate stored JSON, including legacy/manual writes, before presentation.
        validate_exercise({k: getattr(instance, k) for k in
            ('exercise_type', 'question', 'content', 'correct_answer', 'explanation', 'difficulty')})
        data = super().to_representation(instance)
        if instance.exercise_type in ('matching', 'ordering'):
            field, answer = ('right', 'right_ids') if instance.exercise_type == 'matching' else ('items', 'item_ids')
            options = sorted(data['content'][field], key=lambda item: sha256(f'{instance.id}:{item["id"]}'.encode()).digest())
            if [item['id'] for item in options] == instance.correct_answer[answer]:
                options = options[1:] + options[:1]
            data['content'] = {**data['content'], field: options}
        return data


class GeneratedAnswerSerializer(ExerciseSerializer):
    def to_representation(self, instance):
        presentation = super().to_representation(instance)
        passage = None
        if instance.exercise_type == 'fill_in_blank':
            passage = instance.content['sentence'].replace('{{blank}}', '______')
        elif instance.exercise_type == 'multi_blank':
            passage = ' ______ '.join(instance.content['segments'])
        return {
            'id': presentation['id'], 'question': presentation['question'], 'passage': passage,
            'correct_answer_text': format_correct_answer(instance.exercise_type, instance.content, instance.correct_answer),
            'explanation': instance.explanation,
        }
