from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Sum
from rest_framework.exceptions import APIException

class SourceQuotaExceeded(APIException):
    status_code = 413
    default_detail = 'Source quota exceeded. Delete existing sources or reduce the upload size.'

from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.pagination import PageNumberPagination

from .models import SourceMaterial
from .serializers import SourceMaterialSerializer


class ContentPagination(PageNumberPagination):
    page_size = 20


class SourceMaterialViewSet(mixins.CreateModelMixin, mixins.ListModelMixin,
                            mixins.RetrieveModelMixin, mixins.DestroyModelMixin,
                            viewsets.GenericViewSet):
    throttle_scope = None
    serializer_class = SourceMaterialSerializer
    pagination_class = ContentPagination

    def get_queryset(self):
        return SourceMaterial.objects.filter(user=self.request.user)

    def get_throttles(self):
        if self.action == 'create':
            self.throttle_scope = 'source_create'
        return super().get_throttles()

    def perform_create(self, serializer):
        data = serializer.validated_data
        upload = data.get('file')
        size = len(data.get('raw_text', '').encode('utf-8')) + len(data.get('url', '').encode('utf-8'))
        size += upload.size if upload else 0
        instance = SourceMaterial(user=self.request.user, input_bytes=size, **data)
        stored_name = None
        try:
            with transaction.atomic():
                # Every API create/delete locks the same owner, including concurrent uploads.
                get_user_model().objects.select_for_update().get(pk=self.request.user.pk)
                sources = SourceMaterial.objects.filter(user=self.request.user)
                used = sources.aggregate(total=Sum('input_bytes'))['total'] or 0
                if sources.count() >= settings.SOURCE_USER_MAX_COUNT or used + size > settings.SOURCE_USER_MAX_BYTES:
                    raise SourceQuotaExceeded()
                if upload:
                    stored_name = instance.file.field.generate_filename(instance, upload.name)
                    stored_name = instance.file.storage.save(stored_name, upload, max_length=instance.file.field.max_length)
                    instance.file = stored_name
                instance.save()
                serializer.instance = instance
        except Exception:
            if stored_name:
                instance.file.storage.delete(stored_name)
            raise

    def perform_destroy(self, instance):
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=self.request.user.pk)
            instance.delete()


    @action(detail=True, methods=["post"], throttle_scope="source_process")
    def process(self, request, pk=None):
        from ai.exceptions import ProcessingError
        from ai.services.source_processing import process_source
        from exercises.tasks import queue_additional_exercises
        source = self.get_object()
        try:
            result = process_source(source.pk, request.user)
        except ProcessingError as exc:
            return Response({"detail": str(exc)}, status=exc.status_code)
        # Repeating a finished request must not start another paid job.
        if source.exercise_status != "completed":
            queue_additional_exercises(request, source.pk)
        return Response(result)

    @action(detail=True, methods=["get"])
    def knowledge(self, request, pk=None):
        from knowledge.models import Subject, Topic
        from knowledge.serializers import ConceptSerializer, SubjectSerializer, TopicSerializer
        source = self.get_object()
        concepts = (
            source.concepts.filter(topic__subject__user=request.user)
            .select_related("topic__subject").prefetch_related("source_materials")
        )
        page = self.paginate_queryset(concepts)
        topic_ids = {c.topic_id for c in page}
        topics = Topic.objects.filter(pk__in=topic_ids, subject__user=request.user)
        subjects = Subject.objects.filter(topics__in=topics, user=request.user).distinct()
        return self.get_paginated_response({
            "subjects": SubjectSerializer(subjects, many=True).data,
            "topics": TopicSerializer(topics, many=True).data,
            "concepts": ConceptSerializer(page, many=True).data,
        })
