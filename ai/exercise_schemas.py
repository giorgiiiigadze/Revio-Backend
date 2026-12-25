from typing import Annotated, Literal
from pydantic import Field, StringConstraints, create_model, field_validator, model_validator
from ai.schemas import StrictModel

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]

OptionID = Annotated[str, StringConstraints(min_length=1, max_length=20)]


class Option(StrictModel):
    id: OptionID
    text: Short

class ChoiceContent(StrictModel):
    options: list[Option] = Field(min_length=4, max_length=4)

class ChoiceAnswer(StrictModel):
    option_id: str

class EmptyContent(StrictModel):
    pass

class FlashAnswer(StrictModel):
    text: Short

class BlankContent(StrictModel):
    # Encode the placeholder rule in the provider schema too, rather than
    # discovering a formatting violation only after a paid response completes.
    sentence: Text = Field(pattern=r'^[^{}]*\{\{blank\}\}[^{}]*$')

class BlankAnswer(StrictModel):
    case_sensitive: bool = False
    accepted_answers: list[Short] = Field(min_length=1, max_length=10)

class RecallAnswer(StrictModel):
    reference_answer: Text
    key_points: list[Short] = Field(min_length=1, max_length=10)

    @field_validator('key_points')
    @classmethod
    def unique_points(cls, points):
        return list(dict.fromkeys(points))

class BaseExercise(StrictModel):
    exercise_type: str
    question: Text
    explanation: Text
    difficulty: Literal['easy', 'medium', 'hard']

class Choice(BaseExercise):
    exercise_type: Literal['multiple_choice']
    content: ChoiceContent
    correct_answer: ChoiceAnswer

    @model_validator(mode='after')
    def valid_options(self):
        options = self.content.options
        if len({o.id for o in options}) != 4 or len({' '.join(o.text.split()).casefold() for o in options}) != 4:
            raise ValueError('Options must be distinct')
        if self.correct_answer.option_id not in {o.id for o in options}:
            raise ValueError('Invalid option reference')
        return self

class Flashcard(BaseExercise):
    exercise_type: Literal['flashcard']
    content: EmptyContent
    correct_answer: FlashAnswer

class Blank(BaseExercise):
    exercise_type: Literal['fill_in_blank']
    content: BlankContent
    correct_answer: BlankAnswer

    @model_validator(mode='after')
    def valid_blank(self):
        sentence = self.content.sentence
        if sentence.count('{{blank}}') != 1 or '{{' in sentence.replace('{{blank}}', '') or '}}' in sentence.replace('{{blank}}', ''):
            raise ValueError('Exactly one {{blank}} is required')
        return self

class Recall(BaseExercise):
    exercise_type: Literal['active_recall']
    content: EmptyContent
    correct_answer: RecallAnswer


def option_ids(options):
    ids = {option.id for option in options}
    texts = {' '.join(option.text.split()).casefold() for option in options}
    if len(ids) != len(options) or len(texts) != len(options):
        raise ValueError('Options must be distinct.')
    return ids


class MatchingContent(StrictModel):
    left: list[Option] = Field(min_length=3, max_length=5)
    right: list[Option] = Field(min_length=3, max_length=5)


class MatchingAnswer(StrictModel):
    right_ids: list[OptionID] = Field(min_length=3, max_length=5)


class Matching(BaseExercise):
    exercise_type: Literal['matching']
    content: MatchingContent
    correct_answer: MatchingAnswer

    @model_validator(mode='after')
    def validate_pairs(self):
        left = option_ids(self.content.left)
        right = option_ids(self.content.right)
        ids = self.correct_answer.right_ids
        if len(left) != len(right) or len(ids) != len(right) or set(ids) != right:
            raise ValueError('Each item must have exactly one match.')
        return self


class OrderingContent(StrictModel):
    items: list[Option] = Field(min_length=3, max_length=6)


class OrderingAnswer(StrictModel):
    item_ids: list[OptionID] = Field(min_length=3, max_length=6)


class Ordering(BaseExercise):
    exercise_type: Literal['ordering']
    content: OrderingContent
    correct_answer: OrderingAnswer

    @model_validator(mode='after')
    def validate_sequence(self):
        items = option_ids(self.content.items)
        ids = self.correct_answer.item_ids
        if len(ids) != len(items) or set(ids) != items:
            raise ValueError('The answer must order every item exactly once.')
        return self


class SelectAllAnswer(StrictModel):
    option_ids: list[OptionID] = Field(min_length=2, max_length=3)


class SelectAll(BaseExercise):
    exercise_type: Literal['select_all']
    content: ChoiceContent
    correct_answer: SelectAllAnswer

    @model_validator(mode='after')
    def validate_selection(self):
        options = option_ids(self.content.options)
        ids = self.correct_answer.option_ids
        if len(set(ids)) != len(ids) or not set(ids) < options:
            raise ValueError('Select at least two distinct correct options and leave a distractor.')
        return self


Segment = Annotated[str, StringConstraints(max_length=500)]


class MultiBlankContent(StrictModel):
    segments: list[Segment] = Field(min_length=3, max_length=5)


class MultiBlankAnswer(StrictModel):
    blanks: list[BlankAnswer] = Field(min_length=2, max_length=4)


class MultiBlank(BaseExercise):
    exercise_type: Literal['multi_blank']
    content: MultiBlankContent
    correct_answer: MultiBlankAnswer

    @model_validator(mode='after')
    def validate_segments(self):
        segments = self.content.segments
        if (len(segments) != len(self.correct_answer.blanks) + 1
                or any(not segment.strip() for segment in segments[1:-1])
                or any('{{' in segment or '}}' in segment for segment in segments)):
            raise ValueError('Each blank must have its own position between segments.')
        return self


# Plain unions emit anyOf, supported by OpenAI Structured Outputs.
# Literal exercise_type fields still enforce the matching content/answer shape.
ExerciseData = Choice | Flashcard | Blank | Recall | Matching | Ordering | SelectAll | MultiBlank

class ConceptExercises(StrictModel):
    concept_id: str
    exercises: list[ExerciseData] = Field(max_length=16)

class GeneratedExercises(StrictModel):
    concepts: list[ConceptExercises] = Field(min_length=1, max_length=5)


EXERCISE_SCHEMAS = {
    'multiple_choice': Choice,
    'flashcard': Flashcard,
    'fill_in_blank': Blank,
    'active_recall': Recall,
    'matching': Matching,
    'ordering': Ordering,
    'select_all': SelectAll,
    'multi_blank': MultiBlank,
}


def exercise_batch_schema(concepts):
    """Fix concept slots and type counts in the schema, not model-written IDs.

    Slot names are stable across requests and contain no database identifiers.
    The caller alone maps concept_1, concept_2, ... back to its owned concepts.
    """
    if not 1 <= len(concepts) <= 5:
        raise ValueError('Exercise batches require between one and five concepts.')
    identifiers = [concept['concept_id'] for concept in concepts]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError('Exercise batch concepts must be distinct.')
    slots = {}
    for index, concept in enumerate(concepts, 1):
        requested = concept['requested_types']
        optional = concept.get('optional_types', ())
        if (not requested and not optional) or (set(requested) | set(optional)) - EXERCISE_SCHEMAS.keys():
            raise ValueError('Unsupported exercise types requested.')
        fields = {}
        for kind, count in requested.items():
            if type(count) is not int or not 1 <= count <= 4:
                raise ValueError('Invalid exercise count requested.')
            fields[kind] = (list[EXERCISE_SCHEMAS[kind]], Field(min_length=count, max_length=count))
        for kind in optional:
            if kind in fields:
                raise ValueError('An exercise type cannot be both required and optional.')
            fields[kind] = (list[EXERCISE_SCHEMAS[kind]], Field(min_length=0, max_length=1))
        slot_schema = create_model(f'ExerciseSlot{index}', __base__=StrictModel, **fields)
        slots[f'concept_{index}'] = (slot_schema, ...)
    slots_schema = create_model('ExerciseSlots', __base__=StrictModel, **slots)
    return create_model('GeneratedExerciseBatch', __base__=StrictModel, concepts=(slots_schema, ...))
