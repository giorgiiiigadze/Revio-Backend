from itertools import groupby

from django.db.models import F, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce
from rest_framework import generics, serializers
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from exercises.models import Exercise, ReviewSession, ReviewSessionExercise
from exercises.serializers import ExerciseSerializer, UsableExerciseList
from exercises.services.practice import compatible_sessions
from exercises.types import supported_types
from sources.models import SourceMaterial


class HomeCatalogPagination(PageNumberPagination):
    page_size = 100


class HomeCatalogSerializer(serializers.ModelSerializer):
    exercise = ExerciseSerializer(source='*', read_only=True)
    source_title = serializers.CharField(source='home_source_title', read_only=True)
    concept_title = serializers.CharField(source='concept.title', read_only=True)
    subject_id = serializers.UUIDField(source='concept.topic.subject_id', read_only=True)
    subject_title = serializers.CharField(source='concept.topic.subject.title', read_only=True)
    illustration_key = serializers.CharField(source='concept.topic.subject.category', read_only=True)

    class Meta:
        list_serializer_class = UsableExerciseList
        model = Exercise
        fields = ('exercise', 'source_title', 'concept_title', 'subject_id', 'subject_title', 'illustration_key')


class HomeCatalog(generics.ListAPIView):
    """Exercise cards and their labels, without source text or answer data."""
    serializer_class = HomeCatalogSerializer
    pagination_class = HomeCatalogPagination

    def get_queryset(self):
        # Match the previous client traversal: prefer the newest source linked to a concept
        # and keep exercise creation order within each source.
        sources = SourceMaterial.objects.filter(
            user=self.request.user, concepts__id=OuterRef('concept_id')
        ).order_by('-created_at', '-id')
        return (
            Exercise.objects.filter(concept__topic__subject__user=self.request.user,
                                    exercise_type__in=supported_types(self.request))
            .select_related('concept__topic__subject')
            .annotate(
                home_source_id=Subquery(sources.values('id')[:1]),
                home_source_title=Coalesce(Subquery(sources.values('title')[:1]), Value('Practice')),
                home_source_created_at=Subquery(sources.values('created_at')[:1]),
            )
            .order_by(
                F('home_source_created_at').desc(nulls_last=True),
                F('home_source_id').desc(nulls_last=True),
                'created_at', 'id',
            )
        )


class HomeProgress(APIView):
    """Compact completion and resume information for the Home cards."""
    throttle_scope = 'practice_read'

    def get(self, request):
        assignments = ReviewSessionExercise.objects.filter(session__user=request.user)
        completed = list(
            assignments.filter(attempt__evaluation_status='completed', exercise__isnull=False)
            .order_by().values_list('original_exercise_id', flat=True).distinct()
        )
        visible_sessions = compatible_sessions(ReviewSession.objects.filter(user=request.user, status='in_progress'),
                                               supported_types(request))
        active = (
            assignments.filter(session__in=visible_sessions)
            .order_by('session_id', 'position')
            .values('session_id', 'session__last_activity_at', 'original_exercise_id',
                    'position', 'skipped_at', 'revealed_at', 'attempt__created_at',
                    'attempt__evaluation_status')
        )
        sessions = []
        for session_id, group in groupby(active, key=lambda row: row['session_id']):
            rows = list(group)
            interacted = []
            remaining = 0
            for row in rows:
                timestamps = [
                    value for value in (row['skipped_at'], row['revealed_at'], row['attempt__created_at'])
                    if value is not None
                ]
                if timestamps:
                    interacted.append((max(timestamps), row['position'], row))
                if row['skipped_at'] is None and row['attempt__evaluation_status'] != 'completed':
                    remaining += 1
            if interacted:
                latest = max(interacted, key=lambda item: (item[0], item[1]))[2]
                sessions.append({
                    'session_id': session_id,
                    'exercise_id': latest['original_exercise_id'],
                    'total_exercises': len(rows),
                    'remaining_exercises': remaining,
                    'last_activity_at': latest['session__last_activity_at'],
                })
        return Response({'completed_exercise_ids': completed, 'sessions': sessions})
