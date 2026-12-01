import json

from django.conf import settings
from openai import APIError, APITimeoutError, OpenAI, RateLimitError
from pydantic import ValidationError

from ai.exceptions import GenerationError
from ai.prompts import SYSTEM_PROMPT
from ai.schemas import GeneratedKnowledge


def generate(source_type, text, candidates):
    if not settings.OPENAI_API_KEY or not settings.OPENAI_MODEL:
        raise GenerationError("AI processing is not configured.", 503)
    try:
        with OpenAI(api_key=settings.OPENAI_API_KEY, timeout=settings.AI_REQUEST_TIMEOUT,
                    max_retries=settings.AI_MAX_RETRIES) as client:
            response = client.responses.parse(
                model=settings.OPENAI_MODEL, store=False,
                max_output_tokens=settings.AI_MAX_OUTPUT_TOKENS,
                input=[{"role": "system", "content": SYSTEM_PROMPT},
                       {"role": "user", "content": json.dumps({"source_type": source_type,
                        "source_text": text, "candidates": candidates})}],
                text_format=GeneratedKnowledge,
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
    except (APIError, ValidationError, ValueError):
        raise GenerationError("AI service returned an invalid response. Please retry.", 502) from None
