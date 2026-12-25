from django.conf import settings
from django.shortcuts import get_object_or_404
from rest_framework import generics
from rest_framework.response import Response
from rest_framework.views import APIView
from ai.exceptions import ProcessingError
from exercises.models import Exercise
from exercises.serializers import ExerciseSerializer, GeneratedAnswerSerializer
from exercises.types import ALL_TYPES, supported_types
from knowledge.models import Concept
from sources.models import SourceMaterial
from sources.views import ContentPagination

class ExerciseDetail(generics.RetrieveAPIView):
    serializer_class = ExerciseSerializer
    def get_queryset(self):
        return Exercise.objects.filter(concept__topic__subject__user=self.request.user,
                                       exercise_type__in=supported_types(self.request))

class ExerciseList(generics.ListAPIView):
    serializer_class = ExerciseSerializer
    pagination_class = ContentPagination
    def get_queryset(self):
        queryset = Exercise.objects.filter(concept__topic__subject__user=self.request.user,
                                           exercise_type__in=supported_types(self.request))
        if 'concept_id' in self.kwargs:
            concept = get_object_or_404(Concept, pk=self.kwargs['concept_id'], topic__subject__user=self.request.user)
            queryset = queryset.filter(concept=concept)
        else:
            source = get_object_or_404(SourceMaterial, pk=self.kwargs['source_id'], user=self.request.user)
            queryset = queryset.filter(concept__source_materials=source).distinct()
        for field in ('exercise_type', 'difficulty'):
            if field in self.request.query_params:
                queryset = queryset.filter(**{field: self.request.query_params[field]})
        return queryset


class GeneratedAnswers(ExerciseList):
    serializer_class = GeneratedAnswerSerializer

class ExerciseGenerate(APIView):
    throttle_scope = 'exercise_generate'
    def post(self, request, source_id):
        from exercises.services.generation import generate_for_source
        source = get_object_or_404(SourceMaterial, pk=source_id, user=request.user)
        if request.data:
            return Response({'detail': 'Generation parameters are server controlled.'}, status=400)
        try:
            return Response(generate_for_source(source.pk, request.user))
        except ProcessingError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)


class ExerciseGenerateMore(APIView):
    throttle_scope = 'exercise_generate'

    def post(self, request, source_id):
        from exercises.services.generation import generate_for_source

        if not settings.STRUCTURED_EXERCISES_ENABLED or supported_types(request) != ALL_TYPES:
            return Response({'detail': 'Additional exercise generation is unavailable.'}, status=404)
        if request.data:
            return Response({'detail': 'Generation parameters are server controlled.'}, status=400)
        try:
            return Response(generate_for_source(source_id, request.user, structured=True))
        except ProcessingError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
