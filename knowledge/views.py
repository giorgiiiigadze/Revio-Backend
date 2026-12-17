from django.contrib.auth import get_user_model
from django.db import transaction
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
        concepts = self.get_object().concepts.select_related("topic__subject").prefetch_related("source_materials")
        return self.get_paginated_response(ConceptSerializer(self.paginate_queryset(concepts), many=True).data)


class ConceptViewSet(mixins.RetrieveModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    serializer_class = ConceptSerializer

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        # Serialize deletion with library writes and session creation for the owner.
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        return super().destroy(request, *args, **kwargs)

    def get_queryset(self):
        return (
            Concept.objects.filter(topic__subject__user=self.request.user)
            .select_related("topic__subject").prefetch_related("source_materials")
        )
