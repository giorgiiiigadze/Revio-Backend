from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction, close_old_connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase
from ai.exceptions import GenerationError
from ai.evaluation import RecallEvaluation, evaluate_recall
from exercises.models import Exercise, ReviewSession, ReviewSessionExercise, ExerciseAttempt
from exercises.services import practice
from exercises.services.evaluation import evaluate, normalize
from exercises.tests.helpers import generated
from exercises.types import LEGACY_TYPES
from knowledge.models import Subject, Topic, Concept
from sources.models import SourceMaterial
from users.models import User

BASE = '/api/practice/sessions/'


def fixtures(user):
    source = SourceMaterial.objects.create(user=user, source_type='text', raw_text='Notes')
    subject = Subject.objects.create(user=user,title='Math')
    topic = Topic.objects.create(subject=subject,title='Gradients')
    concept = Concept.objects.create(topic=topic,title='Chain rule',explanation='Differentiate composite functions')
    concept.source_materials.add(source)
    rows = generated([{'concept_id':str(concept.pk),'requested_types':{k:1 for k in LEGACY_TYPES}}])['concepts']
    exercises = {d['exercise_type']:Exercise.objects.create(concept=concept,**d) for d in rows[0]['exercises']}
    return source, subject, topic, concept, exercises


def ai_result(score=1.0, assessment='correct'):
    return {'score':score,'assessment':assessment,'feedback':'A helpful explanation.',
            'demonstrated_key_points':['One key point'] if score else [],
            'missing_key_points':[] if score else ['One key point'],'misconceptions':[]}


class PracticeTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('practice@example.com')
        self.other = User.objects.create_user('else@example.com')
        self.source,self.subject,self.topic,self.concept,self.exercises = fixtures(self.user)
        self.client.force_authenticate(self.user)
        self.session = practice.create_session(self.user,'source',self.source.pk,12)
        self.url = BASE+str(self.session.pk)+'/'

    def post(self, action, data=None):
        return self.client.post(self.url+action+'/',data or {},format='json')

    def answer(self, kind, answer, **extra):
        return self.post('answer',{'exercise_id':str(self.exercises[kind].pk), 'submission_id':str(uuid4()),'answer':answer,**extra})

    def test_all_scopes_and_order(self):
        for kind,obj in [('source',self.source),('subject',self.subject),('topic',self.topic),('concept',self.concept)]:
            response = self.client.post(BASE,{'scope_type':kind,'scope_id':str(obj.pk)},format='json')
            self.assertEqual(response.status_code,201,response.data)
            self.assertEqual([r['position'] for r in response.data['exercises']],list(range(4)))
            self.assertEqual(response.data['exercises'],self.client.get(BASE+response.data['id']+'/').data['exercises'])

    def test_invalid_and_empty_scope(self):
        for data in [{},{'scope_type':'bad','scope_id':str(self.source.pk)}, {'scope_type':'source','scope_id':'bad'},
                     {'scope_type':'source','scope_id':str(self.source.pk),'size':51},
                     {'scope_type':'source','scope_id':str(self.source.pk),'size':0},
                     {'scope_type':'source','scope_id':str(self.source.pk),'subject_id':str(self.subject.pk)}]:
            self.assertEqual(self.client.post(BASE,data,format='json').status_code,400)
        empty = Subject.objects.create(user=self.user,title='Empty')
        self.assertEqual(self.client.post(BASE,{'scope_type':'subject','scope_id':str(empty.pk)},format='json').status_code,400)

    def test_confidentiality_and_history(self):
        data = self.client.get(self.url).data
        self.assertIs(data['has_started'], False)
        for row in data['exercises']:
            for key in ['correct_answer','explanation','key_points','concept','snapshot']:
                self.assertNotIn(key,row)
        response = self.client.get(BASE+'?status=in_progress')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.data['count'],1)
        self.assertEqual(self.client.get(BASE+'?status=bogus').status_code,400)

    def test_last_activity_tracks_saved_progress(self):
        initial = self.session.last_activity_at
        skip = {'exercise_id': str(self.exercises['flashcard'].pk)}
        with patch('django.utils.timezone.now', return_value=initial + timedelta(minutes=1)):
            self.assertEqual(self.post('skip', skip).status_code, 200)
        self.session.refresh_from_db()
        skipped_at = self.session.last_activity_at
        self.assertEqual(skipped_at, initial + timedelta(minutes=1))

        with patch('django.utils.timezone.now', return_value=initial + timedelta(minutes=2)):
            self.assertEqual(self.post('skip', skip).status_code, 200)
            self.assertEqual(self.client.get(self.url).data['last_activity_at'], skipped_at)
            self.assertEqual(self.client.get(BASE).data['results'][0]['last_activity_at'], skipped_at)
        self.session.refresh_from_db()
        self.assertEqual(self.session.last_activity_at, skipped_at)

        with patch('django.utils.timezone.now', return_value=initial + timedelta(minutes=3)):
            self.assertEqual(self.answer('multiple_choice', {'option_id': '1'}).status_code, 200)
        self.session.refresh_from_db()
        self.assertEqual(self.session.last_activity_at, initial + timedelta(minutes=3))

    def test_authentication_and_isolation(self):
        for method,path,data in [('get',self.url,{}),('post',self.url+'complete/',{}),('post',self.url+'answer/',{'exercise_id':str(self.exercises['multiple_choice'].pk),'submission_id':str(uuid4()),'answer':{'option_id':'1'}})]:
            self.client.force_authenticate(None)
            self.assertEqual(getattr(self.client,method)(path,data,format='json').status_code,401)
            self.client.force_authenticate(self.other)
            self.assertEqual(getattr(self.client,method)(path,data,format='json').status_code,404)
        for kind,obj in [('source',self.source),('subject',self.subject),('topic',self.topic),('concept',self.concept)]:
            self.assertEqual(self.client.post(BASE,{'scope_type':kind,'scope_id':str(obj.pk)},format='json').status_code,404)
        self.assertEqual(self.client.get(BASE).data['count'],0)

    @patch('ai.services.llm.request_structured')
    def test_choice_and_idempotence(self, provider):
        payload = {'exercise_id':str(self.exercises['multiple_choice'].pk),'submission_id':str(uuid4()),'answer':{'option_id':'1'}}
        result = self.post('answer',payload)
        self.assertEqual(result.status_code,200,result.data)
        self.assertTrue(result.data['is_correct'])
        self.assertIs(self.client.get(self.url).data['has_started'], True)
        self.assertEqual(result.data['score'],1)
        self.assertEqual(self.post('answer',payload).data,result.data)
        payload['answer']={'option_id':'2'}
        self.assertEqual(self.post('answer',payload).status_code,409)
        self.assertEqual(ExerciseAttempt.objects.count(),1)
        provider.assert_not_called()

    def test_wrong_choice_and_invalid_payloads(self):
        for answer in [{'option_id':'x'},{'option_id':1},{'option_id':'1','score':1},[],{}, {'text':'answer'}]:
            self.assertEqual(self.answer('multiple_choice',answer).status_code,400)
        self.assertFalse(self.answer('multiple_choice',{'option_id':'0'}).data['is_correct'])
        self.assertEqual(self.answer('fill_in_blank',{'text':'x'*4001}).status_code,400)
        self.assertEqual(self.answer('fill_in_blank',{'text':'chain'},score=1).status_code,400)
        self.assertEqual(self.answer('fill_in_blank',{'text':'chain'},response_time_ms=-1).status_code,400)

    def test_blank_normalization_and_sensitivity(self):
        row = self.session.assignments.get(exercise=self.exercises['fill_in_blank'])
        for answer in [' CHAIN ', 'Chain', 'chain']:
            self.assertTrue(evaluate(row.snapshot,{'text':answer})['is_correct'])
        for answer in ['', ' ', 'chain!', 'chains']:
            self.assertFalse(evaluate(row.snapshot,{'text':answer})['is_correct'])
        self.assertEqual(normalize('  caf\u0065\u0301  au\n lait '),'café au lait')
        row.snapshot['correct_answer']['case_sensitive']=True
        self.assertFalse(evaluate(row.snapshot,{'text':'CHAIN'})['is_correct'])
        self.assertTrue(evaluate(row.snapshot,{'text':'chain'})['is_correct'])
        self.assertTrue(self.answer('fill_in_blank',{'text':' CHAIN '}).data['is_correct'])

    @patch('ai.services.llm.request_structured')
    def test_flashcard_reveal_and_ratings(self, provider):
        self.assertEqual(self.answer('flashcard',{'rating':'good'}).status_code,409)
        data={'exercise_id':str(self.exercises['flashcard'].pk)}
        first=self.post('reveal',data)
        self.assertEqual(first.status_code,200)
        self.assertIs(self.client.get(self.url).data['has_started'], True)
        self.assertEqual(self.post('reveal',data).data,first.data)
        self.assertIn('correct_answer',next(r for r in self.client.get(self.url).data['exercises'] if r['exercise_type']=='flashcard'))
        self.assertEqual(self.answer('flashcard',{'rating':'perfect'}).status_code,400)
        result=self.answer('flashcard',{'rating':'good'})
        self.assertEqual(result.status_code,200)
        self.assertIsNone(result.data['is_correct'])
        self.assertIsNone(result.data['score'])
        self.assertEqual(result.data['rating'],'good')
        for rating in ['again','hard','good','easy']:
            row=self.session.assignments.get(exercise=self.exercises['flashcard'])
            self.assertEqual(evaluate(row.snapshot,{'rating':rating})['rating'],rating)
        provider.assert_not_called()

    def test_membership_and_reveal_type(self):
        self.assertEqual(self.post('reveal',{'exercise_id':str(self.exercises['multiple_choice'].pk)}).status_code,400)
        for action in ['skip','reveal','answer']:
            data={'exercise_id':str(uuid4())}
            if action=='answer': data.update(submission_id=str(uuid4()),answer={'text':'abc'})
            self.assertEqual(self.post(action,data).status_code,404)

    def test_skip_completion_and_terminal_states(self):
        self.assertEqual(self.post('complete').status_code,409)
        for exercise in self.exercises.values():
            data={'exercise_id':str(exercise.pk)}
            self.assertEqual(self.post('skip',data).status_code,200)
            self.assertEqual(self.post('skip',data).status_code,200)
        self.assertIs(self.client.get(self.url).data['has_started'], True)
        result=self.post('complete')
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.data['skipped_exercises'],4)
        self.assertIsNone(result.data['average_objective_score'])
        self.assertIsNone(result.data['objective_accuracy_percentage'])
        self.assertEqual(self.post('complete').data,result.data)
        self.assertEqual(self.post('abandon').status_code,409)
        self.assertEqual(self.answer('multiple_choice',{'option_id':'1'}).status_code,409)
        self.assertEqual(self.post('reveal',{'exercise_id':str(self.exercises['flashcard'].pk)}).status_code,409)

    def test_abandon_preserves_attempts(self):
        self.answer('multiple_choice',{'option_id':'1'})
        first=self.post('abandon')
        self.assertEqual(first.status_code,200)
        self.assertEqual(first.data['answered_exercises'],1)
        self.assertEqual(self.post('abandon').data,first.data)
        self.assertEqual(self.post('complete').status_code,409)
        self.assertEqual(self.answer('fill_in_blank',{'text':'chain'}).status_code,409)
        self.assertEqual(ExerciseAttempt.objects.count(),1)

    @patch('ai.services.llm.request_structured')
    def test_recall_categories(self, provider):
        for score,category in [(1.,'correct'),(.7,'partially_correct'),(0.,'incorrect'),(0.,'irrelevant')]:
            session=practice.create_session(self.user,'concept',self.concept.pk,4)
            provider.return_value=ai_result(score,category)
            result=practice.submit(self.user,session.pk,self.exercises['active_recall'].pk,uuid4(),{'text':'An alternative explanation'})
            self.assertEqual(result['score'],score)
            self.assertEqual(result['assessment'],category)
            self.assertEqual(result['is_correct'],category=='correct')

    @patch('ai.services.llm.request_structured')
    def test_ai_invalid_outputs_are_recoverable(self, provider):
        for invalid in [{},ai_result(2.),ai_result(.5,'correct'),ai_result(0.,'partially_correct'),
                        {**ai_result(),'missing_key_points':['invented']}, {**ai_result(),'feedback':''}]:
            session=practice.create_session(self.user,'concept',self.concept.pk,4)
            provider.return_value=invalid
            with self.assertRaises(GenerationError):
                practice.submit(self.user,session.pk,self.exercises['active_recall'].pk,uuid4(),{'text':'answer'})
            attempt=ExerciseAttempt.objects.get(session_exercise__session=session)
            self.assertEqual(attempt.evaluation_status,'failed')
            self.assertIsNone(attempt.score)

    @patch('ai.services.llm.request_structured')
    def test_failed_retry_and_reuse(self, provider):
        payload={'exercise_id':str(self.exercises['active_recall'].pk),'submission_id':str(uuid4()),'answer':{'text':'A correct alternative explanation'}}
        provider.side_effect=GenerationError('AI request timed out. Please retry.',504)
        self.assertEqual(self.post('answer',payload).status_code,504)
        self.assertEqual(self.post('complete').status_code,409)
        self.assertEqual(self.post('answer',payload).data['evaluation_status'],'failed')
        self.assertEqual(provider.call_count,1)
        provider.side_effect=None
        provider.return_value=ai_result()
        retry={**payload,'retry_failed':True}
        self.assertEqual(self.post('answer',retry).data['score'],1)
        self.assertEqual(self.post('answer',retry).data['score'],1)
        self.assertEqual(provider.call_count,2)
        self.assertEqual(ExerciseAttempt.objects.count(),1)

    @patch('ai.services.llm.request_structured')
    def test_interrupted_evaluation_requires_explicit_retry(self, provider):
        row=self.session.assignments.get(exercise=self.exercises['active_recall'])
        attempt=ExerciseAttempt.objects.create(session_exercise=row,submission_id=uuid4(),submitted_answer={'text':'answer'},evaluation_method='ai',evaluation_status='processing',processing_token=uuid4(),processing_started_at=timezone.now()-timedelta(seconds=1000),evaluation_count=1)
        result=practice.submit(self.user,self.session.pk,row.original_exercise_id,attempt.submission_id,attempt.submitted_answer)
        self.assertEqual(result['evaluation_status'],'failed')
        provider.assert_not_called()
        provider.return_value=ai_result()
        result=practice.submit(self.user,self.session.pk,row.original_exercise_id,attempt.submission_id,attempt.submitted_answer,retry_failed=True)
        self.assertEqual(result['evaluation_status'],'completed')
        provider.assert_called_once()

    @patch('ai.services.llm.request_structured')
    def test_processing_duplicate_and_abandon_blocked(self, provider):
        row=self.session.assignments.get(exercise=self.exercises['active_recall'])
        attempt=ExerciseAttempt.objects.create(session_exercise=row,submission_id=uuid4(),submitted_answer={'text':'answer'},evaluation_method='ai',evaluation_status='processing',processing_started_at=timezone.now(),processing_token=uuid4())
        result=practice.submit(self.user,self.session.pk,row.original_exercise_id,attempt.submission_id,attempt.submitted_answer)
        self.assertEqual(result['evaluation_status'],'processing')
        self.assertEqual(self.post('abandon').status_code,409)
        provider.assert_not_called()

    @patch('ai.services.llm.request_structured')
    def test_empty_recall_does_not_charge(self, provider):
        result=self.answer('active_recall',{'text':'  '})
        self.assertEqual(result.data['score'],0)
        provider.assert_not_called()

    @override_settings(PRACTICE_AI_HOURLY_LIMIT=1)
    @patch('ai.services.llm.request_structured',return_value=ai_result())
    def test_ai_cost_limit(self, provider):
        self.assertEqual(self.answer('active_recall',{'text':'answer'}).status_code,200)
        session=practice.create_session(self.user,'concept',self.concept.pk,4)
        with self.assertRaises(practice.CostLimit):
            practice.submit(self.user,session.pk,self.exercises['active_recall'].pk,uuid4(),{'text':'another answer'})
        self.assertEqual(provider.call_count,1)

    def test_history_survives_content_change_and_deletion(self):
        self.answer('multiple_choice',{'option_id':'1'})
        exercise=self.exercises['multiple_choice']
        exercise.correct_answer={'option_id':'2'}
        exercise.save()
        self.subject.delete()
        data=self.client.get(self.url).data
        row=next(r for r in data['exercises'] if r['exercise_type']=='multiple_choice')
        self.assertEqual(row['attempt']['correct_answer'],{'option_id':'1'})
        self.assertTrue(row['attempt']['is_correct'])
        self.assertEqual(ExerciseAttempt.objects.count(),1)
        self.assertEqual(len(data['exercises']),4)

    @patch('ai.services.llm.request_structured',return_value=ai_result(.5,'partially_correct'))
    def test_mixed_metrics(self, provider):
        self.answer('multiple_choice',{'option_id':'1'})
        self.answer('fill_in_blank',{'text':'wrong'})
        self.answer('active_recall',{'text':'partial'})
        self.post('reveal',{'exercise_id':str(self.exercises['flashcard'].pk)})
        self.answer('flashcard',{'rating':'hard'})
        result=self.post('complete').data
        for key,value in [('answered_exercises',4),('objective_answer_count',3),('correct_answers',1),('partially_correct_answers',1),('incorrect_answers',1),('objective_accuracy_percentage',33.33),('average_objective_score',.5)]:
            self.assertEqual(result[key],value)
        self.assertEqual(result['flashcard_ratings']['hard'],1)
        self.assertEqual(self.client.get(self.url).data['results'],result)

    def test_flashcards_only_metrics(self):
        session=practice.create_session(self.user,'concept',self.concept.pk,4)
        session.assignments.exclude(exercise=self.exercises['flashcard']).delete()
        practice.reveal_or_skip(self.user,session.pk,self.exercises['flashcard'].pk,reveal=True)
        practice.submit(self.user,session.pk,self.exercises['flashcard'].pk,uuid4(),{'rating':'easy'})
        result=practice.finalize(self.user,session.pk)
        self.assertIsNone(result['objective_accuracy_percentage'])
        self.assertIsNone(result['average_objective_score'])
        self.assertEqual(result['objective_answer_count'],0)

    def test_database_constraints(self):
        row=self.session.assignments.first()
        with self.assertRaises(IntegrityError),transaction.atomic():
            ReviewSessionExercise.objects.create(session=self.session,exercise=row.exercise,original_exercise_id=row.original_exercise_id,concept_id_snapshot=self.concept.pk,snapshot=row.snapshot,position=99)
        with self.assertRaises(IntegrityError),transaction.atomic():
            ExerciseAttempt.objects.create(session_exercise=row,submission_id=uuid4(),submitted_answer={},evaluation_method='deterministic',score=2)
        with self.assertRaises(IntegrityError),transaction.atomic():
            ExerciseAttempt.objects.create(session_exercise=row,submission_id=uuid4(),submitted_answer={},evaluation_method='self_assessment',score=1)
        with self.assertRaises(IntegrityError),transaction.atomic():
            ReviewSession.objects.filter(pk=self.session.pk).update(status='completed')

    @override_settings(REST_FRAMEWORK={**settings.REST_FRAMEWORK,'DEFAULT_THROTTLE_RATES':{**settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES'],'practice_create':'1/hour'}})
    def test_creation_rate_limit(self):
        # ScopedRateThrottle resolves rates from its class attribute.
        from rest_framework.throttling import ScopedRateThrottle
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES,{'practice_create':'1/hour'}):
            data={'scope_type':'source','scope_id':str(self.source.pk)}
            self.assertEqual(self.client.post(BASE,data,format='json').status_code,201)
            self.assertEqual(self.client.post(BASE,data,format='json').status_code,429)


class PracticeConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user=User.objects.create_user('parallel@example.com')
        self.source,_,_,self.concept,self.exercises=fixtures(self.user)
        self.session=practice.create_session(self.user,'concept',self.concept.pk,4)

    def run_thread(self, fn):
        close_old_connections()
        try:
            return fn()
        finally:
            close_old_connections()

    def test_concurrent_identical_answers(self):
        sid=uuid4()
        def work():
            return self.run_thread(lambda:practice.submit(self.user,self.session.pk,self.exercises['multiple_choice'].pk,sid,{'option_id':'1'}))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:work(),range(2)))
        self.assertEqual(results[0]['attempt_id'],results[1]['attempt_id'])
        self.assertEqual(ExerciseAttempt.objects.count(),1)

    def test_concurrent_completion(self):
        for exercise in self.exercises.values():
            practice.reveal_or_skip(self.user,self.session.pk,exercise.pk)
        def work():
            return self.run_thread(lambda:practice.finalize(self.user,self.session.pk))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:work(),range(2)))
        self.assertEqual(results[0],results[1])

    @patch('ai.services.llm.request_structured')
    def test_ai_duplicate_does_not_call_provider_twice(self, provider):
        entered, release=Event(),Event()
        def respond(*args):
            self.assertFalse(transaction.get_connection().in_atomic_block)
            entered.set()
            self.assertTrue(release.wait(10))
            return ai_result()
        provider.side_effect=respond
        sid=uuid4()
        def work():
            return self.run_thread(lambda:practice.submit(self.user,self.session.pk,self.exercises['active_recall'].pk,sid,{'text':'answer'}))
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(work)
            try:
                self.assertTrue(entered.wait(10))
                second=pool.submit(work).result(timeout=10)
                self.assertEqual(second['evaluation_status'],'processing')
                with self.assertRaises(practice.Conflict): practice.finalize(self.user,self.session.pk)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=10)['evaluation_status'],'completed')
        provider.assert_called_once()

class PracticeEdgeTests(APITestCase):
    setUp = PracticeTests.setUp
    post = PracticeTests.post
    answer = PracticeTests.answer

    def test_invalid_session_uuid_is_not_a_server_error(self):
        self.assertEqual(self.client.get(BASE+'------------------------------------/').status_code,404)

    def test_skipped_answer_conflicts_and_unanswered_answers_stay_private(self):
        self.post('skip',{'exercise_id':str(self.exercises['multiple_choice'].pk)})
        self.assertEqual(self.answer('multiple_choice',{'option_id':'1'}).status_code,409)
        for row in self.client.get(self.url).data['exercises']:
            self.assertNotIn('correct_answer',row)

    def test_response_duration_conflict_and_duplicate_submission_identifier(self):
        submission_id=uuid4()
        payload={'exercise_id':str(self.exercises['multiple_choice'].pk),'submission_id':str(submission_id),'answer':{'option_id':'1'},'response_time_ms':10}
        self.assertEqual(self.post('answer',payload).status_code,200)
        self.assertEqual(self.post('answer',{**payload,'response_time_ms':11}).status_code,409)
        other=practice.create_session(self.user,'concept',self.concept.pk,4)
        with self.assertRaises(practice.Conflict):
            practice.submit(self.user,other.pk,self.exercises['multiple_choice'].pk,submission_id,{'option_id':'1'},10)
        self.assertEqual(ExerciseAttempt.objects.count(),1)

    def test_successful_answer_retry_after_completion(self):
        payload={'exercise_id':str(self.exercises['multiple_choice'].pk),'submission_id':str(uuid4()),'answer':{'option_id':'1'}}
        original=self.post('answer',payload).data
        for kind,exercise in self.exercises.items():
            if kind!='multiple_choice': self.post('skip',{'exercise_id':str(exercise.pk)})
        self.assertEqual(self.post('complete').status_code,200)
        self.assertEqual(self.post('answer',payload).data,original)

    @patch('ai.services.llm.request_structured')
    def test_retry_exhaustion_and_provider_failure_sanitized(self, provider):
        provider.side_effect=RuntimeError('PRIVATE PROVIDER INFORMATION')
        payload={'exercise_id':str(self.exercises['active_recall'].pk),'submission_id':str(uuid4()),'answer':{'text':'answer'},'retry_failed':True}
        for _ in range(settings.PRACTICE_MAX_EVALUATION_ATTEMPTS):
            response=self.post('answer',payload)
            self.assertEqual(response.status_code,503)
            self.assertNotIn('PRIVATE',str(response.data))
        self.assertEqual(self.post('answer',payload).data['evaluation_status'],'failed')
        self.assertEqual(provider.call_count,settings.PRACTICE_MAX_EVALUATION_ATTEMPTS)
        attempt=ExerciseAttempt.objects.get()
        self.assertIsNone(attempt.score)
        self.assertIsNone(attempt.is_correct)
        self.assertEqual(self.post('abandon').status_code,200)

    @patch('ai.services.llm.request_structured')
    def test_late_ai_worker_is_fenced_after_abandonment(self, provider):
        def late_result(*args):
            ExerciseAttempt.objects.filter(session_exercise__session=self.session).update(processing_started_at=timezone.now()-timedelta(seconds=1000))
            practice.finalize(self.user,self.session.pk,abandon=True)
            return ai_result()
        provider.side_effect=late_result
        response=self.answer('active_recall',{'text':'answer'})
        self.assertEqual(response.data['evaluation_status'],'failed')
        self.assertIsNone(response.data['score'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status,'abandoned')
        self.assertEqual(self.session.results['answered_exercises'],0)

    def test_answer_rate_limit(self):
        from rest_framework.throttling import ScopedRateThrottle
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES,{'practice_answer':'1/hour'}):
            self.assertEqual(self.answer('multiple_choice',{'option_id':'1'}).status_code,200)
            self.assertEqual(self.answer('fill_in_blank',{'text':'chain'}).status_code,429)

    def test_database_attempt_and_position_uniqueness(self):
        row=self.session.assignments.first()
        ExerciseAttempt.objects.create(session_exercise=row,submission_id=uuid4(),submitted_answer={},evaluation_method='deterministic')
        with self.assertRaises(IntegrityError),transaction.atomic():
            ExerciseAttempt.objects.create(session_exercise=row,submission_id=uuid4(),submitted_answer={},evaluation_method='deterministic')
        with self.assertRaises(IntegrityError),transaction.atomic():
            ReviewSessionExercise.objects.create(session=self.session,original_exercise_id=uuid4(),concept_id_snapshot=self.concept.pk,snapshot=row.snapshot,position=row.position)

    def test_provider_schema_rejects_nonfinite_and_extra_fields(self):
        from pydantic import ValidationError
        for invalid in [ai_result(float('nan')),ai_result(float('inf')),{**ai_result(),'internal':'extra'},ai_result(.9,'incorrect')]:
            with self.assertRaises(ValidationError): RecallEvaluation.model_validate(invalid)

    def test_quality_command_requires_opt_in_and_does_not_call_provider(self):
        from django.core.management import call_command, CommandError
        with patch('ai.services.llm.request_structured') as provider:
            with self.assertRaises(CommandError): call_command('evaluate_recall_quality')
        provider.assert_not_called()
