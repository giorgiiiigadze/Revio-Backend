from types import SimpleNamespace
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from rest_framework.test import APITestCase

from ai.exceptions import ProcessingError
from exercises.services.generation import context_for
from exercises.tests import test_exercises as fixtures
from exercises.tests.helpers import generated
from exercises.validators import validate_generated_presentation


class ExerciseContextTests(SimpleTestCase):
    def test_context_is_relevant_bounded_and_keeps_source_wording(self):
        concept = SimpleNamespace(title='Gravitational force and distance',
            explanation='Increasing distance decreases gravitational force.')
        source = SimpleNamespace(source_type='text', raw_text=(
            'Photosynthesis converts light into chemical energy. '
            'Increasing distance decreases gravitational force. '
            'Mass also affects gravitational force.'))
        context = context_for(concept, source)
        self.assertIn('Increasing distance decreases gravitational force.', context)
        self.assertNotIn('Photosynthesis', context)
        source.raw_text = 'Gravitational force and distance ' * 1000
        self.assertLessEqual(len(context_for(concept, source)), 4000)

    def test_prompt_request_is_not_used_as_factual_context(self):
        source = SimpleNamespace(source_type='prompt', raw_text='Teach me quantum gravity')
        self.assertEqual(context_for(SimpleNamespace(), source), '')

    def test_empty_or_unrelated_source_adds_no_context(self):
        concept = SimpleNamespace(title='Gravity', explanation='Attraction between masses')
        for text in ('', 'Photosynthesis converts light into chemical energy.'):
            self.assertEqual(context_for(concept, SimpleNamespace(source_type='text', raw_text=text)), '')

    def test_blank_question_is_instruction_not_competing_placeholder(self):
        for question in ('Complete the sentence.', 'Fill in the missing word.'):
            validate_generated_presentation({'exercise_type': 'fill_in_blank', 'question': question})
        for question in ('Mass {{blank}}.', 'Mass ______.', 'Mass ...', 'Mass …'):
            with self.assertRaises(ValidationError):
                validate_generated_presentation({'exercise_type': 'fill_in_blank', 'question': question})


class ExerciseQualityPipelineTests(APITestCase):
    setUp = fixtures.ExerciseTests.setUp
    run_generation = fixtures.ExerciseTests.run_generation

    def test_generation_receives_current_source_context_only(self):
        from sources.models import SourceMaterial
        self.source.raw_text = 'Gravity is an attractive force between objects with mass.'
        self.source.save()
        self.concept.title = 'Gravity'
        self.concept.explanation = 'An attractive force between objects with mass.'
        self.concept.save()
        unrelated = SourceMaterial.objects.create(user=self.other, source_type='text',
            raw_text='PRIVATE unrelated source content')
        other_source = SourceMaterial.objects.create(user=self.user, source_type='text',
            raw_text='Gravity PRIVATE context from a different source.')
        self.concept.source_materials.add(other_source)
        self.run_generation()
        payload = self.provider.call_args.args[0][0]
        self.assertEqual(payload['source_type'], 'text')
        self.assertEqual(payload['source_context'], self.source.raw_text)
        self.assertNotIn(unrelated.raw_text, str(self.provider.call_args))
        self.assertNotIn(other_source.raw_text, str(self.provider.call_args))

    def test_inconsistent_blank_question_rejects_complete_batch(self):
        from exercises.models import Exercise
        def invalid(batch):
            result = generated(batch)
            blank = next(e for e in result['concepts'][0]['exercises'] if e['exercise_type'] == 'fill_in_blank')
            blank['question'] = 'The mass ______.'
            return result
        self.provider.side_effect = invalid
        with self.assertRaises(ProcessingError) as error:
            self.run_generation()
        self.assertEqual(error.exception.status_code, 502)
        self.assertEqual(Exercise.objects.count(), 0)
        self.source.refresh_from_db()
        self.assertEqual(self.source.exercise_status, 'failed')
        self.provider.side_effect = generated
        self.assertEqual(self.run_generation()['exercises_created'], 4)

    def test_read_only_retrieval_of_legacy_blank_is_not_broken(self):
        from exercises.models import Exercise
        self.run_generation()
        blank = Exercise.objects.get(exercise_type='fill_in_blank')
        blank.question = 'Complete: the ______ rule calculates gradients.'
        blank.save()
        response = self.client.get(f'/api/exercises/{blank.pk}/')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('correct_answer', response.data)
