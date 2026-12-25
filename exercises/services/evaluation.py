"""Evaluation is independent of transport and database lifecycle."""
import re
import unicodedata
from rest_framework.exceptions import ValidationError
from ai.evaluation import evaluate_recall, CORRECT_THRESHOLD
from exercises.services.answer_text import format_correct_answer
from exercises.types import STRUCTURED_TYPES

RATINGS = ('again', 'hard', 'good', 'easy')
STRUCTURED_ANSWERS = {
    'matching': ('right_ids', 'right'),
    'ordering': ('item_ids', 'items'),
    'select_all': ('option_ids', 'options'),
    'multi_blank': ('texts', 'segments'),
}

# PostgreSQL cannot store null characters or unpaired surrogates.
UNSTORABLE = re.compile('[\x00\ud800-\udfff]')


def reject_unstorable(values):
    if any(UNSTORABLE.search(value) for value in values):
        raise ValidationError({'answer': 'Answer contains unsupported characters.'})


def validate_answer(snapshot, answer, max_length):
    kind = snapshot['exercise_type']
    if kind in STRUCTURED_TYPES:
        validate_structured_answer(kind, snapshot['content'], answer, max_length)
        return
    key = 'option_id' if kind == 'multiple_choice' else 'rating' if kind == 'flashcard' else 'text'
    if not isinstance(answer, dict) or set(answer) != {key} or not isinstance(answer[key], str):
        raise ValidationError({'answer': f'Expected exactly one string field: {key}.'})
    if len(answer[key]) > max_length:
        raise ValidationError({'answer': 'Answer is too long.'})
    reject_unstorable([answer[key]])
    if kind == 'multiple_choice' and answer[key] not in {o['id'] for o in snapshot['content']['options']}:
        raise ValidationError({'answer': 'Unknown option identifier.'})
    if kind == 'flashcard' and answer[key] not in RATINGS:
        raise ValidationError({'answer': 'Invalid self-assessment rating.'})


def validate_structured_answer(kind, content, answer, max_length):
    key, field = STRUCTURED_ANSWERS[kind]
    if not isinstance(answer, dict) or set(answer) != {key} or not isinstance(answer[key], list):
        raise ValidationError({'answer': f'Expected exactly one list field: {key}.'})
    values = answer[key]
    options = content[field]
    if not 1 <= len(values) <= len(options) or not all(isinstance(value, str) for value in values):
        raise ValidationError({'answer': 'Invalid answer entries.'})
    if sum(map(len, values)) > max_length:
        raise ValidationError({'answer': 'Answer is too long.'})
    reject_unstorable(values)
    if kind == 'multi_blank':
        if len(values) != len(options) - 1 or not any(value.strip() for value in values):
            raise ValidationError({'answer': 'Provide a value for each blank and fill in at least one.'})
        return
    selected = [value for value in values if value] if kind == 'matching' else values
    if not selected or len(set(selected)) != len(selected) or not set(selected) <= {option['id'] for option in options}:
        raise ValidationError({'answer': 'Use distinct identifiers from the question.'})
    if kind != 'select_all' and len(values) != len(options):
        raise ValidationError({'answer': 'Use every item exactly once.'})


def normalize(text, case_sensitive=False):
    text = ' '.join(unicodedata.normalize('NFC', text).split())
    return text if case_sensitive else text.casefold()


def blank_correct(text, reference):
    sensitive = reference.get('case_sensitive', False)
    return bool(text.strip()) and normalize(text, sensitive) in {
        normalize(answer, sensitive) for answer in reference['accepted_answers']
    }


def evaluate_structured(snapshot, answer):
    kind = snapshot['exercise_type']
    key, _ = STRUCTURED_ANSWERS[kind]
    submitted = answer[key]
    content = snapshot['content']
    expected = snapshot['correct_answer']
    if kind == 'multi_blank':
        references = expected['blanks']
        score = sum(blank_correct(text, blank) for text, blank in zip(submitted, references)) / len(references)
    else:
        ids = expected[key]
        if kind == 'matching':
            score = sum(actual == wanted for actual, wanted in zip(submitted, ids)) / len(ids)
        elif kind == 'ordering':
            score = float(submitted == ids)
        else:
            selected = set(submitted)
            score = len(selected) / len(ids) if selected <= set(ids) else 0.0
    return {
        'is_correct': score == 1, 'score': score,
        'assessment': 'correct' if score == 1 else 'partially_correct' if score > 0 else 'incorrect',
        'feedback': snapshot['explanation'], 'reference_text': format_correct_answer(kind, content, expected),
    }


def evaluate(snapshot, answer):
    kind = snapshot['exercise_type']
    if kind in STRUCTURED_TYPES:
        return evaluate_structured(snapshot, answer)
    if kind == 'flashcard':
        return {'is_correct': None, 'score': None, 'feedback': snapshot['explanation'], 'rating': answer['rating']}
    if kind == 'active_recall':
        result = evaluate_recall(snapshot, answer['text'])
        return {**result, 'is_correct': result['score'] >= CORRECT_THRESHOLD}
    if kind == 'multiple_choice':
        correct = answer['option_id'] == snapshot['correct_answer']['option_id']
    else:
        correct = blank_correct(answer['text'], snapshot['correct_answer'])
    return {'is_correct': correct, 'score': float(correct), 'assessment': 'correct' if correct else 'incorrect',
            'feedback': snapshot['explanation']}
