from django.conf import settings
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from ai.exceptions import ProcessingError
from exercises.models import ReviewSession
from exercises.services import practice
from exercises.types import ALL_TYPES, supported_types
from sources.views import ContentPagination

class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) - set(self.fields):
            raise serializers.ValidationError({'non_field_errors':['Unexpected request fields.']})
        return super().to_internal_value(data)

class CreateSession(StrictSerializer):
    scope_type = serializers.ChoiceField(choices=['source','subject','topic','concept'])
    scope_id = serializers.UUIDField()
    size = serializers.IntegerField(min_value=1, required=False)

    def validate_size(self, value):
        if value > settings.PRACTICE_MAX_SIZE:
            raise serializers.ValidationError('Session size exceeds the configured maximum.')
        return value

class ExerciseRequest(StrictSerializer):
    exercise_id = serializers.UUIDField()

class AnswerRequest(ExerciseRequest):
    submission_id = serializers.UUIDField()
    answer = serializers.JSONField()
    response_time_ms = serializers.IntegerField(min_value=0,max_value=86400000,required=False,allow_null=True)
    retry_failed = serializers.BooleanField(default=False)

class PracticeViewSet(viewsets.GenericViewSet):
    lookup_value_regex = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
    pagination_class = ContentPagination

    def get_throttles(self):
        self.throttle_scope = 'practice_create' if self.action=='create' else 'practice_answer' if self.action=='answer' else 'practice_read'
        return super().get_throttles()

    def list(self, request):
        qs = ReviewSession.objects.filter(user=request.user)
        status = request.query_params.get('status')
        if status:
            if status not in ['in_progress','completed','abandoned']:
                raise serializers.ValidationError({'status':'Invalid session status.'})
            qs = qs.filter(status=status)
        if status is None or status == 'in_progress':
            qs = practice.compatible_sessions(qs, supported_types(request), include_terminal=status is None)
        page = self.paginate_queryset(qs)
        # History is deliberately compact; detail is the resume endpoint.
        return self.get_paginated_response([{'id':str(s.pk),'status':s.status,'session_type':s.session_type,'scope_type':s.scope_type,
            'scope_id':str(s.scope_id) if s.scope_id else None,'started_at':s.started_at,'last_activity_at':s.last_activity_at,
            'completed_at':s.completed_at,'results':s.results} for s in page])

    def create(self, request):
        data = CreateSession(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        session = practice.create_session(request.user, values['scope_type'], values['scope_id'],
                                          values.get('size', settings.PRACTICE_DEFAULT_SIZE), supported_types(request))
        return Response(practice.session_data(session),status=201)

    def retrieve(self, request, pk=None):
        session = practice.owned_session(request.user, pk)
        practice.require_compatible_session(session, supported_types(request))
        return Response(practice.session_data(session))

    def check_client(self, request, pk):
        types = supported_types(request)
        if types != ALL_TYPES:
            practice.require_compatible_session(practice.owned_session(request.user, pk), types)

    @action(detail=True, methods=['post'])
    def answer(self, request, pk=None):
        data = AnswerRequest(data=request.data)
        data.is_valid(raise_exception=True)
        self.check_client(request, pk)
        try:
            result = practice.submit(request.user, pk, **data.validated_data)
        except ProcessingError as exc:
            return Response({'detail':str(exc),'session_id':str(pk),'evaluation_status':'failed'},status=exc.status_code)
        return Response(result,status=202 if result['evaluation_status']=='processing' else 200)

    @action(detail=True, methods=['post'])
    def reveal(self, request, pk=None):
        data = ExerciseRequest(data=request.data)
        data.is_valid(raise_exception=True)
        self.check_client(request, pk)
        return Response(practice.reveal_or_skip(request.user,pk,**data.validated_data,reveal=True))

    @action(detail=True, methods=['post'])
    def skip(self, request, pk=None):
        data = ExerciseRequest(data=request.data)
        data.is_valid(raise_exception=True)
        self.check_client(request, pk)
        return Response(practice.reveal_or_skip(request.user,pk,**data.validated_data))

    def terminal(self, request, pk, abandon=False):
        data = StrictSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        self.check_client(request, pk)
        return Response(practice.finalize(request.user,pk,abandon=abandon))

    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        return self.terminal(request,pk)

    @action(detail=True, methods=['post'])
    def abandon(self, request, pk=None):
        return self.terminal(request,pk,abandon=True)
