"""Opt-in, paid model quality check; never discovered by the automated suite."""
import hashlib
import json
from pathlib import Path
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from ai.evaluation import evaluate_recall, PROMPT
from ai.exceptions import ProcessingError

class Command(BaseCommand):
    help = 'Run representative recall grading cases. Requires --allow-paid; may incur OpenAI charges.'

    def add_arguments(self, parser):
        parser.add_argument('--allow-paid', action='store_true')
        parser.add_argument('--dataset', type=Path, default=Path(__file__).resolve().parents[2]/'evaluation'/'recall_quality.json')

    def handle(self, *args, **options):
        if not options['allow_paid']:
            raise CommandError('Paid evaluation is disabled. Explicitly pass --allow-paid to opt in.')
        dataset = json.loads(options['dataset'].read_text())
        self.stdout.write(json.dumps({'model':settings.OPENAI_MODEL,'rubric_sha256':hashlib.sha256(PROMPT.encode()).hexdigest()}))
        passed = 0
        for case in dataset['cases']:
            try:
                result = evaluate_recall(dataset['snapshot'],case['answer'])
                ok = result['assessment'] == case['assessment'] and case['min_score'] <= result['score'] <= case['max_score']
                passed += ok
                self.stdout.write(json.dumps({'case':case['id'],'pass':ok,'assessment':result['assessment'],'score':result['score']}))
            except ProcessingError:
                self.stdout.write(json.dumps({'case':case['id'],'pass':False,'error':'evaluation_failed'}))
        self.stdout.write(f'{passed}/{len(dataset["cases"])} cases passed')
        if passed != len(dataset['cases']):
            raise CommandError('Quality expectations were not met; inspect grading before changing the rubric.')
