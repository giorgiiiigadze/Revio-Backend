from rest_framework import serializers
from exercises.models import Exercise
from exercises.validators import validate_exercise

class ExerciseSerializer(serializers.ModelSerializer):
    class Meta:
        model = Exercise
        fields = ('id', 'concept_id', 'exercise_type', 'question', 'content', 'difficulty')
        read_only_fields = fields

    def to_representation(self, instance):
        # Revalidate stored JSON, including legacy/manual writes, before presentation.
        validate_exercise({k: getattr(instance, k) for k in
            ('exercise_type', 'question', 'content', 'correct_answer', 'explanation', 'difficulty')})
        return super().to_representation(instance)
