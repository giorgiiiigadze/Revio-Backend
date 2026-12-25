def format_correct_answer(kind, content, expected):
    if kind == 'flashcard':
        return expected['text']
    if kind == 'active_recall':
        return expected['reference_answer']
    if kind == 'fill_in_blank':
        return ', '.join(expected['accepted_answers'])
    if kind == 'multi_blank':
        return numbered(', '.join(blank['accepted_answers']) for blank in expected['blanks'])
    if kind == 'matching':
        labels = {option['id']: option['text'] for option in content['right']}
        return '\n'.join(f'{left["text"]} → {labels[right]}'
                         for left, right in zip(content['left'], expected['right_ids']))
    if kind == 'ordering':
        labels = {item['id']: item['text'] for item in content['items']}
        return numbered(labels[item] for item in expected['item_ids'])
    labels = {option['id']: option['text'] for option in content['options']}
    if kind == 'multiple_choice':
        return labels[expected['option_id']]
    return '\n'.join(labels[item] for item in expected['option_ids'])


def numbered(lines):
    return '\n'.join(f'{index}. {line}' for index, line in enumerate(lines, 1))
