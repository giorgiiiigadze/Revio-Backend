import hashlib
import re
import unicodedata
from pydantic import TypeAdapter, ValidationError as SchemaError
from django.core.exceptions import ValidationError
from ai.exercise_schemas import ExerciseData

def question_key(question):
    normalized = ' '.join(unicodedata.normalize('NFKC', question).split()).casefold()
    return hashlib.sha256(normalized.encode()).hexdigest()

def validate_exercise(data):
    try:
        return TypeAdapter(ExerciseData).validate_python(data).model_dump()
    except SchemaError:
        raise ValidationError('Invalid exercise data.') from None


def validate_generated_presentation(data):
    # The instruction must not present a competing blank format or repeat a
    # second sentence. Apply to new generation, preserving legacy retrieval.
    if data['exercise_type'] == 'fill_in_blank' and (
            '{{' in data['question'] or '}}' in data['question']
            or re.search(r'_{2,}|\.{3}|…', data['question'])):
        raise ValidationError('Blank exercises require a separate instruction and sentence.')
