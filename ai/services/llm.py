import json
import logging

from django.conf import settings
from openai import APIError, APITimeoutError, OpenAI, RateLimitError
from pydantic import ValidationError

from ai.exceptions import GenerationError
from ai.prompts import SYSTEM_PROMPT
from ai.schemas import GeneratedKnowledge

logger = logging.getLogger(__name__)


def validation_diagnostics(error):
    """Only server-defined field names/codes; never rejected input or messages."""
    safe_parts = {
        'subjects', 'topics', 'concepts', 'title', 'description', 'explanation',
        'existing_id', 'source_evidence', 'concept_id', 'exercises', 'exercise_type',
        'question', 'content', 'correct_answer', 'difficulty', 'options', 'id',
        'text', 'option_id', 'sentence', 'accepted_answers', 'reference_answer',
        'key_points', 'Choice', 'Flashcard', 'Blank', 'Recall',
        'score', 'assessment', 'feedback', 'demonstrated_key_points',
        'missing_key_points', 'misconceptions',
    }
    known_validators = {
        'Options must be distinct': 'duplicate_options',
        'Invalid option reference': 'invalid_option_reference',
        'Exactly one {{blank}} is required': 'invalid_blank_marker',
        'Too many concepts': 'concept_limit',
        'Inconsistent assessment and score': 'assessment_score_mismatch',
        'Overlapping key points': 'overlapping_key_points',
    }
    diagnostics = []
    for item in error.errors(include_url=False, include_input=False)[:8]:
        path = '.'.join(str(part) if isinstance(part, int) or part in safe_parts else '*'
                        for part in item['loc'])
        # Custom validators here have fixed messages, but never log arbitrary
        # exception strings (including when a different provider is injected).
        reason = known_validators.get(str(item.get('ctx', {}).get('error', '')), item['type'])
        diagnostics.append({'path': path, 'reason': reason})
    return diagnostics


def request_structured(prompt, payload, schema):
    if not settings.OPENAI_API_KEY or not settings.OPENAI_MODEL:
        raise GenerationError("AI processing is not configured.", 503)
    try:
        with OpenAI(api_key=settings.OPENAI_API_KEY, timeout=settings.AI_REQUEST_TIMEOUT,
                    max_retries=settings.AI_MAX_RETRIES) as client:
            response = client.responses.parse(
                model=settings.OPENAI_MODEL, store=False,
                max_output_tokens=settings.AI_MAX_OUTPUT_TOKENS,
                input=[{"role": "system", "content": prompt},
                       {"role": "user", "content": json.dumps(payload)}],
                text_format=schema,
            )
        if response.status != "completed":
            raise GenerationError("AI output was incomplete. Please retry.", 502)
        if any(getattr(part, "type", None) == "refusal"
               for item in response.output for part in getattr(item, "content", [])):
            raise GenerationError("AI could not process this material.")
        if response.output_parsed is None:
            raise GenerationError("AI returned an invalid response. Please retry.", 502)
        return response.output_parsed
    except APITimeoutError:
        raise GenerationError("AI request timed out. Please retry.", 504) from None
    except RateLimitError:
        raise GenerationError("AI service is busy. Please retry later.", 503) from None
    except ValidationError as exc:
        logger.warning('AI structured validation failed: schema=%s errors=%s',
                       schema.__name__, validation_diagnostics(exc))
        raise GenerationError("AI returned invalid structured data. Please retry.", 502) from None
    except APIError as exc:
        logger.warning('AI provider request failed: schema=%s status=%s exception=%s',
                       schema.__name__, getattr(exc, 'status_code', None), type(exc).__name__)
        raise GenerationError("AI service returned an invalid response. Please retry.", 502) from None
    except ValueError:
        logger.warning('AI response parsing failed: schema=%s', schema.__name__)
        raise GenerationError("AI service returned an invalid response. Please retry.", 502) from None


def generate(source_type, text, candidates):
    from ai.services.source_evidence import source_passages
    payload = {'source_type': source_type, 'source_text': text, 'candidates': candidates}
    if source_type == 'text':
        payload['source_passages'] = source_passages(text)
    return request_structured(SYSTEM_PROMPT, payload, GeneratedKnowledge)


def generate_exercises(concepts):
    from pydantic import BaseModel
    from ai.exercise_schemas import ConceptExercises, GeneratedExercises, exercise_batch_schema
    from ai.prompts import EXERCISE_PROMPT, STRUCTURED_EXERCISE_PROMPT
    schema = exercise_batch_schema(concepts)
    # Never ask the model to copy UUIDs or determine concept ownership. Required
    # object slots and per-type array lengths also prevent missing/duplicate rows.
    payload = {'concepts': {
        f'concept_{index}': {key: value for key, value in concept.items() if key != 'concept_id'}
        for index, concept in enumerate(concepts, 1)
    }}
    prompt = EXERCISE_PROMPT
    if any(concept.get('optional_types') for concept in concepts):
        prompt += STRUCTURED_EXERCISE_PROMPT
    result = request_structured(prompt, payload, schema)
    parsed = schema.model_validate_json(
        result.model_dump_json() if isinstance(result, BaseModel) else json.dumps(result))
    rows = []
    for index, concept in enumerate(concepts, 1):
        slot = getattr(parsed.concepts, f'concept_{index}')
        kinds = [*concept['requested_types'], *concept.get('optional_types', ())]
        exercises = [exercise for kind in kinds for exercise in getattr(slot, kind)]
        rows.append(ConceptExercises(concept_id=concept['concept_id'], exercises=exercises))
    return GeneratedExercises(concepts=rows)
