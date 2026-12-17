from django.db import IntegrityError, transaction
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from sources.models import SourceMaterial
from users.models import User
from .models import Concept, Subject, Topic


class KnowledgeTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('knowledge@example.com')
        self.other = User.objects.create_user('other@example.com')
        self.subject = Subject.objects.create(user=self.user, title='Mathematics')
        self.topic = Topic.objects.create(subject=self.subject, title='Linear Algebra')
        self.concept = Concept.objects.create(topic=self.topic, title='Eigenvalues', explanation='A scalar associated with a linear transformation.')
        self.source = SourceMaterial.objects.create(user=self.user, source_type='text', raw_text='notes')
        self.concept.source_materials.add(self.source)
        self.other_subject = Subject.objects.create(user=self.other, title='Mathematics')
        self.other_topic = Topic.objects.create(subject=self.other_subject, title='Linear Algebra')
        self.other_concept = Concept.objects.create(topic=self.other_topic, title='Eigenvalues', explanation='private')
        self.other_source = SourceMaterial.objects.create(user=self.other, source_type='text', raw_text='private')
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.user)}')

    def paths(self, subject, topic, concept):
        return [
            '/api/subjects/', f'/api/subjects/{subject.pk}/', f'/api/subjects/{subject.pk}/topics/',
            f'/api/topics/{topic.pk}/', f'/api/topics/{topic.pk}/concepts/', f'/api/concepts/{concept.pk}/',
        ]

    def test_read_endpoints_and_relationships(self):
        for path in self.paths(self.subject, self.topic, self.concept):
            self.assertEqual(self.client.get(path).status_code, 200)
        subjects = self.client.get('/api/subjects/').data
        self.assertEqual(subjects['count'], 1)
        self.assertEqual(subjects['results'][0]['id'], str(self.subject.pk))
        topics = self.client.get(f'/api/subjects/{self.subject.pk}/topics/').data
        self.assertEqual(topics['count'], 1)
        self.assertEqual(topics['results'][0]['subject'], self.subject.pk)
        concepts = self.client.get(f'/api/topics/{self.topic.pk}/concepts/').data
        self.assertEqual(concepts['count'], 1)
        detail = self.client.get(f'/api/concepts/{self.concept.pk}/').data
        self.assertEqual(detail['topic'], self.topic.pk)
        subject = {'id': str(self.subject.pk), 'title': 'Mathematics', 'illustration_key': 'other'}
        self.assertEqual(concepts['results'][0]['subject'], subject)
        self.assertEqual(detail['subject'], subject)
        self.assertEqual(list(detail['source_materials']), [self.source.pk])
        self.assertEqual(self.subject.topics.get(), self.topic)
        self.assertEqual(self.topic.concepts.get(), self.concept)

    def test_isolation_returns_404_including_nested_lists(self):
        for path in self.paths(self.other_subject, self.other_topic, self.other_concept)[1:]:
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_all_knowledge_endpoints_require_authentication(self):
        self.client.credentials()
        for path in self.paths(self.subject, self.topic, self.concept):
            self.assertEqual(self.client.get(path).status_code, 401)

    def test_unsupported_knowledge_methods(self):
        for path in self.paths(self.subject, self.topic, self.concept):
            for method in ('post', 'put', 'patch'):
                with self.subTest(path=path, method=method):
                    self.assertEqual(getattr(self.client, method)(path, {}, format='json').status_code, 405)
        for path in self.paths(self.subject, self.topic, self.concept)[:-1]:
            self.assertEqual(self.client.delete(path).status_code, 405)
        self.assertEqual(self.client.post('/api/topics/', {}).status_code, 404)
        self.assertEqual(self.client.post('/api/concepts/', {}).status_code, 404)

    def test_delete_owned_concept_preserves_source_topic_and_siblings(self):
        sibling = Concept.objects.create(topic=self.topic, title='Eigenvectors', explanation='A related concept.')
        sibling.source_materials.add(self.source)
        path = f'/api/concepts/{self.concept.pk}/'
        self.assertEqual(self.client.delete(path).status_code, 204)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.delete(path).status_code, 404)
        self.assertEqual(list(self.source.concepts.all()), [sibling])
        self.assertTrue(Topic.objects.filter(pk=self.topic.pk, subject=self.subject).exists())

    def test_concept_delete_requires_ownership(self):
        path = f'/api/concepts/{self.other_concept.pk}/'
        self.assertEqual(self.client.delete(path).status_code, 404)
        self.client.credentials()
        self.assertEqual(self.client.delete(f'/api/concepts/{self.concept.pk}/').status_code, 401)
        self.assertTrue(Concept.objects.filter(pk=self.other_concept.pk).exists())

    def test_subject_and_topic_database_case_insensitive_uniqueness(self):
        for create in (
            lambda: Subject.objects.create(user=self.user, title='MATHEMATICS'),
            lambda: Topic.objects.create(subject=self.subject, title='LINEAR ALGEBRA'),
        ):
            with self.assertRaises(IntegrityError), transaction.atomic():
                create()
        another = Subject.objects.create(user=self.user, title='Physics')
        Topic.objects.create(subject=another, title=self.topic.title)
        Concept.objects.create(topic=self.topic, title=self.concept.title, explanation='Different knowledge')
        self.assertEqual(self.topic.concepts.count(), 2)

    def test_database_rejects_cross_user_links_in_both_directions_and_bulk(self):
        for add in (
            lambda: self.concept.source_materials.add(self.other_source),
            lambda: self.other_source.concepts.add(self.concept),
            lambda: Concept.source_materials.through.objects.bulk_create([
                Concept.source_materials.through(concept=self.concept, sourcematerial=self.other_source)
            ]),
        ):
            with self.assertRaises(IntegrityError), transaction.atomic():
                add()
        self.assertEqual(self.concept.source_materials.count(), 1)
        second = SourceMaterial.objects.create(user=self.user, source_type='prompt', raw_text='more')
        self.concept.source_materials.add(second)
        self.assertEqual(self.concept.source_materials.count(), 2)

    def test_database_guards_against_ownership_and_parent_updates(self):
        for change in (
            lambda: SourceMaterial.objects.filter(pk=self.source.pk).update(user=self.other),
            lambda: Subject.objects.filter(pk=self.subject.pk).update(user=self.other),
            lambda: Topic.objects.filter(pk=self.topic.pk).update(subject=self.other_subject),
            lambda: Concept.objects.filter(pk=self.concept.pk).update(topic=self.other_topic),
        ):
            with self.assertRaises(IntegrityError), transaction.atomic():
                change()

    def test_source_deletion_preserves_concept_and_hierarchy_cascades(self):
        self.source.delete()
        self.assertTrue(Concept.objects.filter(pk=self.concept.pk).exists())
        self.assertEqual(self.concept.source_materials.count(), 0)
        self.subject.delete()
        self.assertFalse(Topic.objects.filter(pk=self.topic.pk).exists())
        self.assertFalse(Concept.objects.filter(pk=self.concept.pk).exists())
        self.assertTrue(Concept.objects.filter(pk=self.other_concept.pk).exists())

    def test_user_deletion_cascades_only_own_content(self):
        self.user.delete()
        self.assertFalse(Subject.objects.filter(pk=self.subject.pk).exists())
        self.assertFalse(SourceMaterial.objects.filter(pk=self.source.pk).exists())
        self.assertTrue(SourceMaterial.objects.filter(pk=self.other_source.pk).exists())
