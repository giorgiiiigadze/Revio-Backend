from typing import Annotated, Literal
from pydantic import Field, StringConstraints, create_model, model_validator
from ai.schemas import StrictModel

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]

class Option(StrictModel):
    id: Annotated[str, StringConstraints(min_length=1, max_length=20)]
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

# Plain unions emit anyOf, supported by OpenAI Structured Outputs.
# Literal exercise_type fields still enforce the matching content/answer shape.
ExerciseData = Choice | Flashcard | Blank | Recall

class ConceptExercises(StrictModel):
    concept_id: str
    exercises: list[ExerciseData] = Field(min_length=1, max_length=16)

class GeneratedExercises(StrictModel):
    concepts: list[ConceptExercises] = Field(min_length=1, max_length=5)


EXERCISE_SCHEMAS = {
    'multiple_choice': Choice,
    'flashcard': Flashcard,
    'fill_in_blank': Blank,
    'active_recall': Recall,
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
        if not requested or set(requested) - EXERCISE_SCHEMAS.keys():
            raise ValueError('Unsupported exercise types requested.')
        fields = {}
        for kind, count in requested.items():
            if type(count) is not int or not 1 <= count <= 4:
                raise ValueError('Invalid exercise count requested.')
            fields[kind] = (list[EXERCISE_SCHEMAS[kind]], Field(min_length=count, max_length=count))
        slot_schema = create_model(f'ExerciseSlot{index}', __base__=StrictModel, **fields)
        slots[f'concept_{index}'] = (slot_schema, ...)
    slots_schema = create_model('ExerciseSlots', __base__=StrictModel, **slots)
    return create_model('GeneratedExerciseBatch', __base__=StrictModel, concepts=(slots_schema, ...))
