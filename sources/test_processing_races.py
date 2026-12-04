from unittest.mock import patch

from django.core.cache import cache
from rest_framework.test import APITestCase

from sources.models import SourceMaterial
from sources.views import SourceMaterialViewSet
from users.models import User


class DeletedSourceTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user('deleted-source@example.com')
        self.client.force_authenticate(self.user)
        self.source = SourceMaterial.objects.create(user=self.user, source_type='text', raw_text='Notes')

    def test_process_source_deleted_after_permission_check_returns_404(self):
        original = SourceMaterialViewSet.get_object

        def deleted_after_lookup(view):
            source = original(view)
            SourceMaterial.objects.filter(pk=source.pk).delete()
            return source

        with patch.object(SourceMaterialViewSet, 'get_object', deleted_after_lookup):
            response = self.client.post(f'/api/sources/{self.source.pk}/process/')
        self.assertEqual(response.status_code, 404)

    def test_generate_source_deleted_after_permission_check_returns_404(self):
        from exercises.views import get_object_or_404

        def deleted_after_lookup(*args, **kwargs):
            source = get_object_or_404(*args, **kwargs)
            SourceMaterial.objects.filter(pk=source.pk).delete()
            return source

        with patch('exercises.views.get_object_or_404', deleted_after_lookup):
            response = self.client.post(f'/api/sources/{self.source.pk}/exercises/generate/')
        self.assertEqual(response.status_code, 404)
