"""Evaluation is independent of transport and database lifecycle."""
import unicodedata
from rest_framework.exceptions import ValidationError
from ai.evaluation import evaluate_recall, CORRECT_THRESHOLD

RATINGS = ('again', 'hard', 'good', 'easy')

def validate_answer(snapshot, answer, max_length):
    kind = snapshot['exercise_type']
    key = 'option_id' if kind == 'multiple_choice' else 'rating' if kind == 'flashcard' else 'text'
    if not isinstance(answer, dict) or set(answer) != {key} or not isinstance(answer[key], str):
        raise ValidationError({'answer': f'Expected exactly one string field: {key}.'})
    if len(answer[key]) > max_length:
        raise ValidationError({'answer': 'Answer is too long.'})
    if kind == 'multiple_choice' and answer[key] not in {o['id'] for o in snapshot['content']['options']}:
        raise ValidationError({'answer': 'Unknown option identifier.'})
    if kind == 'flashcard' and answer[key] not in RATINGS:
        raise ValidationError({'answer': 'Invalid self-assessment rating.'})


def normalize(text, case_sensitive=False):
    text = ' '.join(unicodedata.normalize('NFC', text).split())
    return text if case_sensitive else text.casefold()


def evaluate(snapshot, answer):
    kind = snapshot['exercise_type']
    if kind == 'flashcard':
        return {'is_correct': None, 'score': None, 'feedback': snapshot['explanation'], 'rating': answer['rating']}
    if kind == 'active_recall':
        result = evaluate_recall(snapshot, answer['text'])
        return {**result, 'is_correct': result['score'] >= CORRECT_THRESHOLD}
    if kind == 'multiple_choice':
        correct = answer['option_id'] == snapshot['correct_answer']['option_id']
    else:
        sensitive = snapshot['correct_answer'].get('case_sensitive', False)
        correct = bool(answer['text'].strip()) and normalize(answer['text'], sensitive) in {
            normalize(a, sensitive) for a in snapshot['correct_answer']['accepted_answers']}
    return {'is_correct': correct, 'score': float(correct), 'assessment': 'correct' if correct else 'incorrect',
            'feedback': snapshot['explanation']}
