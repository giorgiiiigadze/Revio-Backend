import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, override_settings
from pydantic import ValidationError
from rest_framework.test import APITestCase

from ai.exercise_schemas import exercise_batch_schema
from ai.services import llm
from exercises.models import Exercise
from exercises.services.generation import generate_for_source
from exercises.tests.helpers import generated, slotted
from exercises.types import LEGACY_TYPES
from knowledge.models import Subject, Topic, Concept
from sources.models import SourceMaterial
from users.models import User


class ExerciseBatchContractTests(SimpleTestCase):
    def setUp(self):
        self.batch = [
            {'concept_id': str(uuid4()), 'requested_types': {'multiple_choice': 1, 'flashcard': 1}},
            {'concept_id': str(uuid4()), 'requested_types': {'fill_in_blank': 2, 'active_recall': 1}},
        ]
        self.schema = exercise_batch_schema(self.batch)
        self.data = slotted(self.batch)

    def test_schema_has_fixed_slots_counts_and_no_database_identifiers(self):
        from openai.lib._pydantic import to_strict_json_schema
        schema = to_strict_json_schema(self.schema)
        serialized = json.dumps(schema)
        for concept in self.batch:
            self.assertNotIn(concept['concept_id'], serialized)
        self.assertNotIn('concept_id', serialized)
        self.assertNotIn('oneOf', serialized)
        slots = schema['$defs']['ExerciseSlots']
        self.assertEqual(slots['required'], ['concept_1', 'concept_2'])
        self.assertFalse(slots['additionalProperties'])
        blanks = schema['$defs']['ExerciseSlot2']['properties']['fill_in_blank']
        self.assertEqual((blanks['minItems'], blanks['maxItems']), (2, 2))
        self.schema.model_validate(self.data)

    def test_missing_duplicate_or_fabricated_slots_rejected(self):
        for mutation in ('missing', 'duplicate', 'foreign', 'injected_id'):
            data = deepcopy(self.data)
            if mutation == 'missing': del data['concepts']['concept_2']
            elif mutation == 'duplicate':
                data['concepts'] = {'concept_1': data['concepts']['concept_1']}
            elif mutation == 'foreign': data['concepts'][str(uuid4())] = data['concepts'].pop('concept_2')
            else: data['concepts']['concept_1']['concept_id'] = str(uuid4())
            with self.subTest(mutation=mutation), self.assertRaises(ValidationError):
                self.schema.model_validate(data)

    def test_missing_types_wrong_types_and_wrong_counts_rejected(self):
        for mutation in ('missing', 'wrong_type', 'short', 'long'):
            data = deepcopy(self.data)
            slot = data['concepts']['concept_2']
            if mutation == 'missing': del slot['active_recall']
            elif mutation == 'wrong_type':
                slot['active_recall'] = data['concepts']['concept_1']['flashcard']
            elif mutation == 'short': slot['fill_in_blank'].pop()
            else: slot['fill_in_blank'].append(deepcopy(slot['fill_in_blank'][0]))
            with self.subTest(mutation=mutation), self.assertRaises(ValidationError):
                self.schema.model_validate(data)

    @patch('ai.services.llm.request_structured')
    def test_response_key_order_does_not_choose_concept_ownership(self, request):
        self.data['concepts'] = dict(reversed(list(self.data['concepts'].items())))
        request.return_value = self.data
        original = deepcopy(self.batch)
        parsed = llm.generate_exercises(self.batch)
        self.assertEqual(self.batch, original)
        self.assertEqual([r.concept_id for r in parsed.concepts], [r['concept_id'] for r in self.batch])
        self.assertEqual([len(r.exercises) for r in parsed.concepts], [2, 3])
        payload = request.call_args.args[1]
        for concept in self.batch:
            self.assertNotIn(concept['concept_id'], json.dumps(payload))

    @patch('ai.services.llm.request_structured')
    def test_batch_limits_checked_before_provider_calls(self, request):
        invalid = [[], self.batch * 3,
            [{'concept_id': 'one', 'requested_types': {'flashcard': 0}}],
            [{'concept_id': 'one', 'requested_types': {'flashcard': 5}}],
            [{'concept_id': 'one', 'requested_types': {'flashcard': True}}],
            [{'concept_id': 'one', 'requested_types': {'unsupported': 1}}],
            [{'concept_id': 'one', 'requested_types': {}}],
            [self.batch[0], self.batch[0]]]
        for batch in invalid:
            with self.assertRaises(ValueError): llm.generate_exercises(batch)
        request.assert_not_called()

    def test_blank_marker_is_enforced_by_provider_schema(self):
        schema = self.schema.model_json_schema()
        self.assertIn('pattern', schema['$defs']['BlankContent']['properties']['sentence'])
        for sentence in ('Water becomes _____.', '{{blank}} and {{blank}}', '{{ blank }}'):
            data = deepcopy(self.data)
            data['concepts']['concept_2']['fill_in_blank'][0]['content']['sentence'] = sentence
            with self.assertRaises(ValidationError): self.schema.model_validate(data)


@override_settings(OPENAI_API_KEY='fake-key', OPENAI_MODEL='test-model')
class ExerciseBatchPersistenceTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('batch-contract@example.com')
        self.source = SourceMaterial.objects.create(user=self.user, source_type='text',
            raw_text='Sound travels through air. Vibrations produce sound.', knowledge_generated=True)
        subject = Subject.objects.create(user=self.user, title='Sound')
        topic = Topic.objects.create(subject=subject, title='Sound basics')
        self.concepts = [Concept.objects.create(topic=topic, title=f'Sound {i}',
            explanation='Sound travels through materials.') for i in range(3)]
        self.source.concepts.add(*self.concepts)

    @override_settings(EXERCISE_BATCH_SIZE=3)
    @patch('ai.services.llm.generate_exercises')
    def test_concept_deleted_during_generation_is_omitted(self, provider):
        deleted_id = self.concepts[0].pk
        self.client.force_authenticate(self.user)

        def generate(batch):
            self.assertIn(str(deleted_id), {concept['concept_id'] for concept in batch})
            self.assertEqual(self.client.delete(f'/api/concepts/{deleted_id}/').status_code, 204)
            return generated(batch)

        provider.side_effect = generate
        result = generate_for_source(self.source.pk, self.user)
        self.source.refresh_from_db()
        self.assertEqual(self.source.exercise_status, 'completed')
        self.assertEqual(set(Exercise.objects.values_list('concept_id', flat=True)), {
            concept.pk for concept in self.concepts[1:]
        })
        self.assertEqual(result['exercises_created'], Exercise.objects.count())

    @patch('ai.services.llm.OpenAI')
    def test_sdk_slots_are_mapped_to_owned_concepts_and_reused_on_retry(self, sdk):
        existing = Exercise.objects.create(concept=self.concepts[0], **generated([
            {'concept_id': str(self.concepts[0].pk), 'requested_types': {'flashcard': 1}}
        ])['concepts'][0]['exercises'][0])
        snapshot = (existing.question, existing.correct_answer)
        def parse(**kwargs):
            payload = json.loads(kwargs['input'][1]['content'])
            batch = [{'concept_id': slot, **row} for slot, row in payload['concepts'].items()]
            for concept in self.concepts:
                self.assertNotIn(str(concept.pk), json.dumps(payload))
            result = kwargs['text_format'].model_validate(slotted(batch))
            return SimpleNamespace(status='completed', output=[], output_parsed=result)
        sdk.return_value.__enter__.return_value.responses.parse.side_effect = parse
        result = generate_for_source(self.source.pk, self.user)
        self.assertEqual(result['exercises_created'], 11)
        for concept in self.concepts:
            self.assertEqual(set(concept.exercises.values_list('exercise_type', flat=True)), set(LEGACY_TYPES))
            self.assertEqual(concept.exercises.count(), 4)
        existing.refresh_from_db()
        self.assertEqual((existing.question, existing.correct_answer), snapshot)
        self.assertEqual(generate_for_source(self.source.pk, self.user)['exercises_created'], 0)
        sdk.return_value.__enter__.return_value.responses.parse.assert_called_once()
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'completed')

    @patch('ai.services.llm.OpenAI')
    def test_wrong_slot_response_rolls_back_entire_batch(self, sdk):
        def parse(**kwargs):
            # Bypass SDK parsing to prove the adapter independently validates.
            return SimpleNamespace(status='completed', output=[], output_parsed={'concepts': {
                'foreign-concept': {'flashcard': []}}})
        sdk.return_value.__enter__.return_value.responses.parse.side_effect = parse
        from ai.exceptions import ProcessingError
        with self.assertRaises(ProcessingError) as caught:
            generate_for_source(self.source.pk, self.user)
        self.assertEqual(caught.exception.status_code, 502)
        self.assertEqual(Exercise.objects.count(), 0)
        self.source.refresh_from_db()
        self.assertTrue(self.source.knowledge_generated)
        self.assertEqual(self.source.exercise_status, 'failed')
