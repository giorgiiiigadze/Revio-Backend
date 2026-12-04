from unittest.mock import patch

import httpx
from django.test import SimpleTestCase, override_settings
from openai import APIError
from pydantic import ValidationError

from ai.exceptions import GenerationError
from ai.exercise_schemas import GeneratedExercises
from ai.evaluation import RecallEvaluation
from ai.services import llm
from exercises.tests.helpers import generated


@override_settings(OPENAI_API_KEY='fake-key', OPENAI_MODEL='test-model')
class ProviderDiagnosticTests(SimpleTestCase):
    def recall_data(self, **changes):
        return {'score': 1.0, 'assessment': 'correct', 'feedback': 'PRIVATE feedback',
                'demonstrated_key_points': ['PRIVATE criterion'], 'missing_key_points': [],
                'misconceptions': [], **changes}

    def test_recall_root_failures_have_distinct_content_free_diagnostics(self):
        for data, reason in [
            (self.recall_data(score=0.5), 'assessment_score_mismatch'),
            (self.recall_data(missing_key_points=['PRIVATE criterion']), 'overlapping_key_points'),
        ]:
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationError) as caught:
                    RecallEvaluation.model_validate(data)
                diagnostics = llm.validation_diagnostics(caught.exception)
                self.assertEqual(diagnostics, [{'path': '', 'reason': reason}])
                self.assertNotIn('PRIVATE', str(diagnostics))

    @patch('ai.services.llm.OpenAI')
    def test_recall_sdk_validation_logs_reason_without_retry_or_private_output(self, sdk):
        with self.assertRaises(ValidationError) as error:
            RecallEvaluation.model_validate(self.recall_data(score=0.5))
        parse = sdk.return_value.__enter__.return_value.responses.parse
        parse.side_effect = error.exception
        with self.assertLogs('ai.services.llm', level='WARNING') as logs:
            with self.assertRaises(GenerationError) as caught:
                llm.request_structured('Test rubric', {}, RecallEvaluation)
        self.assertEqual(caught.exception.status_code, 502)
        self.assertIn('assessment_score_mismatch', str(logs.output))
        self.assertNotIn('PRIVATE', str(logs.output))
        self.assertNotIn('assessment_score_mismatch', str(caught.exception))
        parse.assert_called_once()

    def test_recall_field_names_are_safe_and_unknown_fields_stay_hidden(self):
        with self.assertRaises(ValidationError) as caught:
            RecallEvaluation.model_validate(self.recall_data(score=2.0, **{'PRIVATE field': 'PRIVATE input'}))
        diagnostics = llm.validation_diagnostics(caught.exception)
        self.assertIn({'path': 'score', 'reason': 'less_than_equal'}, diagnostics)
        self.assertIn({'path': '*', 'reason': 'extra_forbidden'}, diagnostics)
        self.assertNotIn('PRIVATE', str(diagnostics))

    def test_recall_score_boundaries_keep_strict_validation(self):
        for score, assessment in [(0., 'incorrect'), (0., 'irrelevant'), (0.01, 'partially_correct'),
                                  (0.899, 'partially_correct'), (0.9, 'correct'), (1., 'correct')]:
            with self.subTest(score=score, assessment=assessment):
                RecallEvaluation.model_validate(self.recall_data(score=score, assessment=assessment))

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
