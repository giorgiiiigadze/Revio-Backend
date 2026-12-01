from rest_framework import mixins, viewsets
from rest_framework.decorators import action

from sources.views import ContentPagination
from .models import Concept, Subject, Topic
from .serializers import ConceptSerializer, SubjectSerializer, TopicSerializer


class SubjectViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SubjectSerializer
    pagination_class = ContentPagination

    def get_queryset(self):
        return Subject.objects.filter(user=self.request.user)

    @action(detail=True, methods=["get"])
    def topics(self, request, pk=None):
        topics = self.get_object().topics.all()
        return self.get_paginated_response(TopicSerializer(self.paginate_queryset(topics), many=True).data)


class TopicViewSet(mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    serializer_class = TopicSerializer
    pagination_class = ContentPagination

    def get_queryset(self):
        return Topic.objects.filter(subject__user=self.request.user)

    @action(detail=True, methods=["get"])
    def concepts(self, request, pk=None):
        concepts = self.get_object().concepts.prefetch_related("source_materials")
        return self.get_paginated_response(ConceptSerializer(self.paginate_queryset(concepts), many=True).data)


class ConceptViewSet(mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    serializer_class = ConceptSerializer

    def get_queryset(self):
        return Concept.objects.filter(topic__subject__user=self.request.user).prefetch_related("source_materials")
