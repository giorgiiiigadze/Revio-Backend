from collections import Counter
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from django.db.models import Count, Min, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from sources.views import ContentPagination
from exercises.services.practice import session_data
from exercises.types import supported_types
from knowledge.models import Concept, Subject
from recalls.models import RecallState, RecallReview
from recalls.serializers import ScheduleQuery, CreateRecall, RecallStateSerializer, RecallReviewSerializer
from recalls.services.sessions import create_recall


def midnight(day, zone):
    return datetime.combine(day, time.min, tzinfo=zone)


class RecallView(APIView):
    throttle_scope = 'recall_read'

    def query(self, request):
        serializer = ScheduleQuery(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data.get('subject_id'):
            get_object_or_404(Subject, pk=data['subject_id'], user=request.user)
        return data

    def states(self, user, data):
        states = RecallState.objects.filter(concept__topic__subject__user=user)
        if data.get('subject_id'):
            states = states.filter(concept__topic__subject_id=data['subject_id'])
        return states

    def paginate(self, request, queryset, serializer):
        paginator = ContentPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(serializer(page, many=True).data)


class Summary(RecallView):
    def get(self, request):
        data = self.query(request)
        zone, now = ZoneInfo(data['timezone']), timezone.now()
        today = now.astimezone(zone).date()
        start, end = midnight(today, zone), midnight(today + timedelta(days=1), zone)
        states = self.states(request.user, data)
        result = states.aggregate(
            overdue_count=Count('id', filter=Q(next_review_at__lt=start)),
            due_today_count=Count('id', filter=Q(next_review_at__gte=start, next_review_at__lt=end)),
            available_now_count=Count('id', filter=Q(next_review_at__lte=now)),
            upcoming_count=Count('id', filter=Q(next_review_at__gte=end)),
            next_recall_at=Min('next_review_at', filter=Q(next_review_at__gt=now)))
        reviews = RecallReview.objects.filter(session__user=request.user, reviewed_at__gte=start, reviewed_at__lt=end)
        if data.get('subject_id'):
            reviews = reviews.filter(recall_state__concept__topic__subject_id=data['subject_id'])
        result.update(completed_today_count=reviews.values('concept_id_snapshot').distinct().count(), timezone=data['timezone'])
        return Response(result)


class Due(RecallView):
    def get(self, request):
        data = self.query(request)
        qs = self.states(request.user, data).filter(next_review_at__lte=timezone.now())
        return self.paginate(request, qs.select_related('concept__topic__subject').order_by('next_review_at', 'concept_id'), RecallStateSerializer)


class Upcoming(RecallView):
    def get(self, request):
        data = self.query(request)
        qs = self.states(request.user, data).filter(next_review_at__gt=timezone.now())
        if data.get('start_date'):
            zone = ZoneInfo(data['timezone'])
            qs = qs.filter(next_review_at__gte=midnight(data['start_date'], zone),
                           next_review_at__lt=midnight(data['end_date'] + timedelta(days=1), zone))
        return self.paginate(request, qs.select_related('concept__topic__subject').order_by('next_review_at', 'concept_id'), RecallStateSerializer)


class Schedule(RecallView):
    def get(self, request):
        data = self.query(request)
        if not data.get('start_date'):
            raise ValidationError('start_date and end_date are required.')
        start, end, zone = data['start_date'], data['end_date'], ZoneInfo(data['timezone'])
        qs = self.states(request.user, data).filter(next_review_at__gte=midnight(start, zone),
            next_review_at__lt=midnight(end + timedelta(days=1), zone))
        # Group here: PostgreSQL can lack timezone aliases that Python accepts.
        counts = Counter(due.astimezone(zone).date() for due in qs.values_list('next_review_at', flat=True))
        return Response({'timezone': data['timezone'], 'days': [
            {'date': (day := start + timedelta(days=i)).isoformat(), 'recall_count': counts.get(day, 0)}
            for i in range((end - start).days + 1)]})


class ConceptRecall(RecallView):
    def get(self, request, concept_id):
        concept = get_object_or_404(Concept.objects.select_related('topic__subject'), pk=concept_id, topic__subject__user=request.user)
        state = RecallState.objects.filter(concept=concept).select_related('concept__topic__subject').first()
        return Response({'status': 'scheduled' if state else 'not_started', 'concept_id': str(concept.pk),
                         'recall_state': RecallStateSerializer(state).data if state else None})


class ConceptHistory(RecallView):
    def get(self, request, concept_id):
        # Deleted content has no concept route; its history remains in session results.
        get_object_or_404(Concept, pk=concept_id, topic__subject__user=request.user)
        qs = RecallReview.objects.filter(session__user=request.user, concept_id_snapshot=concept_id)
        return self.paginate(request, qs, RecallReviewSerializer)


class Sessions(RecallView):
    throttle_scope = 'recall_create'

    def post(self, request):
        serializer = CreateRecall(data=request.data)
        serializer.is_valid(raise_exception=True)
        session, created = create_recall(request.user, **serializer.validated_data, allowed_types=supported_types(request))
        return Response(session_data(session), status=201 if created else 200)
