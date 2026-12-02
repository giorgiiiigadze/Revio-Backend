from unittest.mock import patch

import httpx
from django.test import SimpleTestCase, override_settings
from openai import APIError
from pydantic import ValidationError

from ai.exceptions import GenerationError
from ai.exercise_schemas import GeneratedExercises
from ai.services import llm
from exercises.tests.helpers import generated


@override_settings(OPENAI_API_KEY='fake-key', OPENAI_MODEL='test-model')
class ProviderDiagnosticTests(SimpleTestCase):
    def test_schema_diagnostics_exclude_content_and_unknown_field_names(self):
        data = generated([{'concept_id': 'test', 'requested_types': {'flashcard': 1}}])
        data['concepts'][0]['exercises'][0]['content']['PRIVATE learning content and credentials'] = 'SECRET'
        try:
            GeneratedExercises.model_validate(data)
        except ValidationError as error:
            diagnostics = llm.validation_diagnostics(error)
        self.assertTrue(diagnostics)
        self.assertNotIn('PRIVATE', str(diagnostics))
        self.assertNotIn('SECRET', str(diagnostics))
        self.assertIn('extra_forbidden', str(diagnostics))

    @patch('ai.services.llm.OpenAI')
    def test_validation_failure_is_sanitized_and_not_retried(self, sdk):
        data = generated([{'concept_id': 'test', 'requested_types': {'flashcard': 1}}])
        data['concepts'][0]['exercises'][0]['correct_answer'] = {'SECRET': 'PRIVATE'}
        try:
            GeneratedExercises.model_validate(data)
        except ValidationError as error:
            sdk.return_value.__enter__.return_value.responses.parse.side_effect = error
        with self.assertLogs('ai.services.llm', level='WARNING') as logs:
            with self.assertRaises(GenerationError) as caught:
                llm.generate_exercises([{'concept_id': 'test', 'requested_types': {'flashcard': 1}}])
        self.assertEqual(caught.exception.status_code, 502)
        self.assertIn('structured data', str(caught.exception))
        self.assertNotIn('SECRET', str(logs.output) + str(caught.exception))
        self.assertNotIn('PRIVATE', str(logs.output) + str(caught.exception))
        sdk.return_value.__enter__.return_value.responses.parse.assert_called_once()

    @patch('ai.services.llm.OpenAI')
    def test_provider_failure_diagnostics_exclude_exception_body(self, sdk):
        error = APIError('SECRET provider response with PRIVATE source content',
                         request=httpx.Request('POST', 'https://example.com'), body=None)
        sdk.return_value.__enter__.return_value.responses.parse.side_effect = error
        with self.assertLogs('ai.services.llm', level='WARNING') as logs:
            with self.assertRaises(GenerationError): llm.generate_exercises([{'concept_id': 'test', 'requested_types': {'flashcard': 1}}])
        self.assertIn('APIError', str(logs.output))
        self.assertNotIn('SECRET', str(logs.output))
        self.assertNotIn('PRIVATE', str(logs.output))
