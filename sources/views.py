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

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @action(detail=True, methods=["post"], throttle_scope="source_process")
    def process(self, request, pk=None):
        from ai.exceptions import ProcessingError
        from ai.services.source_processing import process_source
        source = self.get_object()
        try:
            return Response(process_source(source.pk, request.user))
        except ProcessingError as exc:
            return Response({"detail": str(exc)}, status=exc.status_code)

    @action(detail=True, methods=["get"])
    def knowledge(self, request, pk=None):
        from knowledge.models import Subject, Topic
        from knowledge.serializers import ConceptSerializer, SubjectSerializer, TopicSerializer
        source = self.get_object()
        concepts = source.concepts.filter(topic__subject__user=request.user).prefetch_related("source_materials")
        page = self.paginate_queryset(concepts)
        topic_ids = {c.topic_id for c in page}
        topics = Topic.objects.filter(pk__in=topic_ids, subject__user=request.user)
        subjects = Subject.objects.filter(topics__in=topics, user=request.user).distinct()
        return self.get_paginated_response({
            "subjects": SubjectSerializer(subjects, many=True).data,
            "topics": TopicSerializer(topics, many=True).data,
            "concepts": ConceptSerializer(page, many=True).data,
        })
