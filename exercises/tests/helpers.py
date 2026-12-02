def generated(batch):
    rows = []
    for concept in batch:
        exercises = []
        for kind, count in concept['requested_types'].items():
            for i in range(count):
                content, answer = {
                    'multiple_choice': ({'options': [{'id': str(n), 'text': f'Option {n}'} for n in range(4)]}, {'option_id': '1'}),
                    'flashcard': ({}, {'text': 'A concise answer'}),
                    'fill_in_blank': ({'sentence': 'The {{blank}} rule calculates gradients.'}, {'accepted_answers': ['chain']}),
                    'active_recall': ({}, {'reference_answer': 'An explanation', 'key_points': ['One key point']}),
                }[kind]
                exercises.append({'exercise_type': kind, 'question': f'{kind} question {i}?', 'content': content,
                    'correct_answer': answer, 'explanation': 'Educational explanation.', 'difficulty': 'easy'})
        rows.append({'concept_id': concept['concept_id'], 'exercises': exercises})
    return {'concepts': rows}


def slotted(batch):
    """Provider-shaped fixture, distinct from the server's normalized records."""
    slots = {}
    for index, row in enumerate(generated(batch)['concepts'], 1):
        groups = {}
        for exercise in row['exercises']:
            groups.setdefault(exercise['exercise_type'], []).append(exercise)
        slots[f'concept_{index}'] = groups
    return {'concepts': slots}
