import hashlib
import json
import re
import unicodedata
from pydantic import TypeAdapter, ValidationError as SchemaError
from django.core.exceptions import ValidationError
from ai.exercise_schemas import ExerciseData

def question_key(question):
    normalized = ' '.join(unicodedata.normalize('NFKC', question).split()).casefold()
    return hashlib.sha256(normalized.encode()).hexdigest()

def exercise_key(kind, question, content):
    def normalize(value):
        return ' '.join(unicodedata.normalize('NFKC', value).split()).casefold()
    identity = [kind, normalize(question)]
    if kind == 'fill_in_blank':
        identity.append(normalize(content.get('sentence', '')))
    elif kind in ('multiple_choice', 'select_all'):
        # IDs and option ordering do not change the task.
        identity.append(sorted(normalize(o['text']) for o in content.get('options', [])))
    elif kind == 'matching':
        identity.extend(sorted(normalize(o['text']) for o in content[key]) for key in ('left', 'right'))
    elif kind == 'ordering':
        identity.append(sorted(normalize(o['text']) for o in content['items']))
    elif kind == 'multi_blank':
        identity.append([normalize(segment) for segment in content['segments']])
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()

def validate_exercise(data):
    try:
        return TypeAdapter(ExerciseData).validate_python(data).model_dump()
    except SchemaError:
        raise ValidationError('Invalid exercise data.') from None


def validate_generated_presentation(data):
    # The instruction must not present a competing blank format or repeat a
    # second sentence. Apply to new generation, preserving legacy retrieval.
    if data['exercise_type'] in ('fill_in_blank', 'multi_blank') and (
            '{{' in data['question'] or '}}' in data['question']
            or re.search(r'_{2,}|\.{3}|…', data['question'])):
        raise ValidationError('Blank exercises require a separate instruction and sentence.')
