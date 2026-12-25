LEGACY_TYPES = ('multiple_choice', 'flashcard', 'fill_in_blank', 'active_recall')
STRUCTURED_TYPES = ('matching', 'ordering', 'select_all', 'multi_blank')
ALL_TYPES = LEGACY_TYPES + STRUCTURED_TYPES


def supported_types(request):
    if request.headers.get('X-Revio-Exercise-Formats') == '2':
        return ALL_TYPES
    return LEGACY_TYPES
