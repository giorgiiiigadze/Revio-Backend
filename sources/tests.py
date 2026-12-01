import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from users.models import User
from .models import SourceMaterial

PDF = b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n'


def pdf(name='lesson.pdf', content=PDF):
    return SimpleUploadedFile(name, content, content_type='application/pdf')


class SourceTests(APITestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.override = override_settings(PRIVATE_SOURCE_ROOT=Path(self.directory.name))
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.user = User.objects.create_user('source@example.com')
        self.other = User.objects.create_user('other@example.com')
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(self.user)}')

    def create(self, payload, format='json'):
        return self.client.post('/api/sources/', payload, format=format)

    def test_supported_types_and_pending_status(self):
        for source_type, content in (
            ('text', {'raw_text': 'Notes'}), ('prompt', {'raw_text': 'Teach me algebra'}),
            ('website', {'url': 'https://example.com/lesson'}),
            ('youtube', {'url': 'http://www.youtube.com/watch?v=abc'}),
            ('pdf', {'file': pdf()}),
        ):
            with self.subTest(source_type=source_type):
                response = self.create({'source_type': source_type, **content}, 'multipart' if source_type == 'pdf' else 'json')
                self.assertEqual(response.status_code, 201, response.data)
                source = SourceMaterial.objects.get(pk=response.data['id'])
                self.assertEqual(source.user, self.user)
                self.assertEqual(response.data['status'], 'pending')
                self.assertEqual(response.data['extracted_text'], '')
                self.assertNotIn('file', response.data)
                self.assertNotIn('error_message', response.data)

    def test_required_fields_and_incompatible_inputs(self):
        for payload in (
            {}, {'source_type': 'invalid'},
            *({'source_type': kind} for kind in ('text', 'prompt', 'pdf', 'website', 'youtube')),
            {'source_type': 'text', 'raw_text': '   '},
            {'source_type': 'prompt', 'raw_text': '\n'},
            {'source_type': 'text', 'raw_text': 'notes', 'url': 'https://example.com'},
            {'source_type': 'website', 'url': 'https://example.com', 'raw_text': 'notes'},
            {'source_type': 'website', 'url': 'ftp://example.com'},
            {'source_type': 'youtube', 'url': 'javascript:alert(1)'},
            {'source_type': 'website', 'url': 'not a url'},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.create(payload).status_code, 400)
        for payload in (
            {'source_type': 'text', 'raw_text': 'notes', 'file': pdf()},
            {'source_type': 'pdf', 'raw_text': 'notes', 'file': pdf()},
            {'source_type': 'pdf', 'url': 'https://example.com', 'file': pdf()},
            {'source_type': 'youtube', 'url': 'https://youtube.com', 'file': pdf()},
        ):
            self.assertEqual(self.create(payload, 'multipart').status_code, 400)
        self.assertEqual(SourceMaterial.objects.count(), 0)

    def test_invalid_pdf_and_size_limit(self):
        for upload in (pdf('lesson.txt'), pdf(content=b'not a pdf'), pdf(content=b'%PDF-1.4 fake'), pdf(content=b'')):
            self.assertEqual(self.create({'source_type': 'pdf', 'file': upload}, 'multipart').status_code, 400)
        with override_settings(SOURCE_MAX_UPLOAD_BYTES=len(PDF)-1):
            self.assertEqual(self.create({'source_type': 'pdf', 'file': pdf()}, 'multipart').status_code, 400)
        with override_settings(SOURCE_MAX_UPLOAD_BYTES=len(PDF)):
            self.assertEqual(self.create({'source_type': 'pdf', 'file': pdf()}, 'multipart').status_code, 201)

    def test_client_cannot_set_owner_or_processing_fields(self):
        response = self.create({'source_type': 'text', 'raw_text': 'notes', 'user': self.other.pk,
                                'status': 'completed', 'extracted_text': 'injected', 'error_message': 'private'})
        self.assertEqual(response.status_code, 201)
        source = SourceMaterial.objects.get(pk=response.data['id'])
        self.assertEqual(source.user, self.user)
        self.assertEqual(source.status, 'pending')
        self.assertEqual(source.extracted_text, '')
        self.assertEqual(source.error_message, '')

    def test_retrieval_pagination_and_deletion(self):
        response = self.create({'source_type': 'text', 'raw_text': 'notes'})
        path = f"/api/sources/{response.data['id']}/"
        self.assertEqual(self.client.get(path).status_code, 200)
        listing = self.client.get('/api/sources/').data
        self.assertEqual(listing['count'], 1)
        self.assertEqual(len(listing['results']), 1)
        self.assertEqual(self.client.patch(path, {'title': 'change'}).status_code, 405)
        self.assertEqual(self.client.delete(path).status_code, 204)
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_private_pdf_storage_and_cleanup(self):
        response = self.create({'source_type': 'pdf', 'file': pdf('../../secret.pdf')}, 'multipart')
        source = SourceMaterial.objects.get(pk=response.data['id'])
        name, storage = source.file.name, source.file.storage
        self.assertTrue(storage.exists(name))
        self.assertNotIn('secret', name)
        with self.assertRaises(ValueError):
            _ = source.file.url
        source.error_message = '/server/private/path: secret error'
        source.save()
        response = self.client.get(f'/api/sources/{source.pk}/')
        self.assertNotIn('secret', str(response.data))
        self.assertEqual(self.client.get('/media/' + name).status_code, 404)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.delete(f'/api/sources/{source.pk}/')
        self.assertFalse(storage.exists(name))

    def test_isolation_and_unauthenticated_requests(self):
        source = SourceMaterial.objects.create(user=self.other, source_type='text', raw_text='private')
        path = f'/api/sources/{source.pk}/'
        self.assertEqual(self.client.get('/api/sources/').data['count'], 0)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.delete(path).status_code, 404)
        self.client.credentials()
        for method, url in (('get', '/api/sources/'), ('post', '/api/sources/'), ('get', path), ('delete', path)):
            self.assertEqual(getattr(self.client, method)(url).status_code, 401)

    def test_pagination_is_bounded_and_stable(self):
        SourceMaterial.objects.bulk_create([
            SourceMaterial(user=self.user, source_type='text', raw_text=f'Note {index}')
            for index in range(21)
        ])
        first = self.client.get('/api/sources/').data
        second = self.client.get('/api/sources/?page=2').data
        self.assertEqual(first['count'], 21)
        self.assertEqual(len(first['results']), 20)
        self.assertEqual(len(second['results']), 1)
        self.assertIsNotNone(first['next'])
        self.assertIsNone(second['next'])
        self.assertNotIn(second['results'][0]['id'], [row['id'] for row in first['results']])
