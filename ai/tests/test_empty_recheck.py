from rest_framework.test import APITestCase
from ai.tests import test_pipeline as fixtures
from ai.exceptions import ProcessingError

class EmptyKnowledgeRecheckTests(APITestCase):
    setUp = fixtures.PipelineTests.setUp
    new_source = fixtures.PipelineTests.new_source
    run_source = fixtures.PipelineTests.run_source

    def test_empty_then_valid_response_recovers_once(self):
        self.mock.side_effect = [{'title':'Empty', 'subjects':[]}, fixtures.output()]
        self.assertEqual(self.run_source()['status'], 'completed')
        self.assertEqual(self.mock.call_count, 2)
        self.assertEqual(self.mock.call_args.args[2], {'subjects':[], 'topics':[], 'concepts':[]})

    def test_repeated_empty_response_has_bound_and_no_writes(self):
        self.mock.return_value = {'title':'Empty', 'subjects':[]}
        with self.assertRaises(ProcessingError) as error: self.run_source()
        self.assertEqual(error.exception.status_code, 502)
        self.assertEqual(self.mock.call_count, 2)
        self.assertEqual(self.source.concepts.count(), 0)
