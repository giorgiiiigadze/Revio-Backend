
from ai.exceptions import ProcessingError
from ai.services.knowledge_generation import candidates_for
from ai.services.source_processing import process_source
from ai.tests import test_pipeline as fixtures

output = fixtures.output
from knowledge.models import Concept, Subject, Topic


from rest_framework.test import APITestCase
class SourceGroundingTests(APITestCase):
    setUp = fixtures.PipelineTests.setUp
    new_source = fixtures.PipelineTests.new_source
    run_source = fixtures.PipelineTests.run_source

    def photosynthesis(self):
        subject = Subject.objects.create(user=self.user, title='Photosynthesis')
        topic = Topic.objects.create(subject=subject, title='Photosynthesis process')
        return Concept.objects.create(topic=topic, title='Chemical Energy', explanation='Energy stored in chemical bonds and released from glucose.')

    def test_unrelated_library_never_sent_as_filler(self):
        self.photosynthesis()
        candidates = candidates_for(self.user, self.source.raw_text)
        self.assertEqual(candidates, {'subjects': [], 'topics': [], 'concepts': []})
        self.run_source()
        self.assertEqual(self.source.concepts.count(), 1)
        self.assertNotIn('Photosynthesis', str(self.mock.call_args))

    def test_relevant_concept_keeps_its_hierarchy(self):
        self.run_source()
        candidates = candidates_for(self.user, self.source.raw_text)
        self.assertEqual([len(candidates[k]) for k in ('subjects','topics','concepts')], [1,1,1])

    def test_fabricated_missing_or_unrelated_evidence_rolls_back(self):
        for evidence in (None, 'A fabricated quotation not in the source.', 'loss'):
            data = output()
            data['subjects'][0]['topics'][0]['concepts'][0]['source_evidence'] = evidence
            self.mock.return_value = data
            with self.assertRaises(ProcessingError): self.run_source()
            self.assertEqual(self.source.concepts.count(), 0)
            self.assertEqual(Subject.objects.count(), 0)

    def test_real_quote_does_not_ground_unrelated_concept(self):
        data = output()
        data['subjects'][0]['topics'][0]['concepts'][0].update(
            title='Chemical Energy', explanation='Energy in chemical bonds released from glucose.')
        self.mock.return_value = data
        with self.assertRaises(ProcessingError): self.run_source()
        self.assertEqual(Concept.objects.count(), 0)

    def test_reused_id_cannot_launder_unrelated_existing_meaning(self):
        from ai.schemas import GeneratedKnowledge
        from ai.services.knowledge_generation import persist
        from django.db import transaction
        import json
        chemical = self.photosynthesis()
        data = output()
        s = data['subjects'][0]
        s['existing_id'] = str(chemical.topic.subject_id)
        s['topics'][0]['existing_id'] = str(chemical.topic_id)
        s['topics'][0]['concepts'][0]['existing_id'] = str(chemical.pk)
        # Even a provider/injected candidate selector returning an unrelated ID
        # cannot bypass validation of the actual stored concept against evidence.
        candidates = {'subjects':[{'id':str(chemical.topic.subject_id)}],
            'topics':[{'id':str(chemical.topic_id)}], 'concepts':[{'id':str(chemical.pk)}]}
        with self.assertRaises(ProcessingError), transaction.atomic():
            persist(self.user, self.source, GeneratedKnowledge.model_validate_json(json.dumps(data)), candidates)
        self.assertEqual(self.source.concepts.count(), 0)

    def test_prompt_source_does_not_require_literal_evidence(self):
        self.source.source_type = 'prompt'
        self.source.raw_text = 'Teach me optimization'
        self.source.save()
        data = output()
        data['subjects'][0]['topics'][0]['concepts'][0]['source_evidence'] = None
        self.mock.return_value = data
        self.run_source()
        self.assertEqual(self.source.concepts.count(), 1)

    def test_gravity_passage_ids_accept_relevant_concepts(self):
        self.source.raw_text = ("Gravity is an attractive force between objects with mass. "
            "Increasing the mass of either object increases the gravitational force between them. "
            "Increasing the distance between objects decreases the gravitational force. "
            "Earth's gravity pulls objects toward its center.")
        self.source.save()
        data = output()
        topic = data['subjects'][0]['topics'][0]
        topic['concepts'] = [
            {'title': 'Gravity', 'explanation': 'An attractive force between objects with mass.',
             'existing_id': None, 'source_evidence': 'passage_1'},
            {'title': 'Mass and gravitational force', 'explanation': 'Increasing mass increases gravitational force.',
             'existing_id': None, 'source_evidence': 'passage_2'},
            {'title': 'Distance and gravitational force', 'explanation': 'Increasing distance decreases gravitational force.',
             'existing_id': None, 'source_evidence': 'passage_3'},
            {'title': "Earth's gravity", 'explanation': 'Pulls objects toward its center.',
             'existing_id': None, 'source_evidence': 'passage_4'}]
        self.mock.return_value = data
        self.run_source()
        self.assertEqual(self.source.concepts.count(), 4)
        self.assertEqual(sum(c.exercises.count() for c in self.source.concepts.all()), 16)

    def test_unknown_passage_rejected_with_safe_diagnostics(self):
        data = output()
        data['subjects'][0]['topics'][0]['concepts'][0]['source_evidence'] = 'passage_999'
        self.mock.return_value = data
        with self.assertLogs('ai.services.knowledge_generation', level='WARNING') as logs:
            with self.assertRaises(ProcessingError): self.run_source()
        self.assertIn('missing_or_invalid_passage', str(logs.output))
        self.assertNotIn(self.source.raw_text, str(logs.output))
        self.assertEqual(self.source.concepts.count(), 0)

    def test_valid_passage_id_does_not_allow_unrelated_concept(self):
        data = output()
        data['subjects'][0]['topics'][0]['concepts'][0].update(
            title='Chemical Energy', explanation='Energy in chemical bonds released from glucose.',
            source_evidence='passage_1')
        self.mock.return_value = data
        with self.assertRaises(ProcessingError): self.run_source()
        self.assertEqual(self.source.concepts.count(), 0)


class PassageTests(__import__('django.test', fromlist=['SimpleTestCase']).SimpleTestCase):
    def test_passages_are_stable_bounded_and_preserve_content(self):
        from ai.services.source_evidence import source_passages
        text = ' '.join(f'Sentence {i}.' for i in range(250))
        passages = source_passages(text)
        self.assertEqual(len(passages), 200)
        self.assertEqual(' '.join(passages.values()), text)
        self.assertEqual(source_passages(text), passages)

    @__import__('unittest.mock', fromlist=['patch']).patch('ai.services.llm.request_structured')
    def test_text_sdk_payload_includes_passage_references(self, request):
        from ai.services.llm import generate
        generate('text', 'Gravity attracts objects. Mass affects force.', {})
        payload = request.call_args.args[1]
        self.assertEqual(payload['source_passages'], {
            'passage_1': 'Gravity attracts objects.', 'passage_2': 'Mass affects force.'})
        generate('prompt', 'Teach gravity', {})
        self.assertNotIn('source_passages', request.call_args.args[1])
