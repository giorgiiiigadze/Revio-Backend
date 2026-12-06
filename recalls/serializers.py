from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.conf import settings
from rest_framework import serializers
from exercises.practice_views import StrictSerializer
from recalls.models import RecallState, RecallReview


class ScheduleQuery(StrictSerializer):
    timezone = serializers.CharField(default='UTC', max_length=100)
    subject_id = serializers.UUIDField(required=False)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)
    page = serializers.IntegerField(min_value=1, required=False)

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise serializers.ValidationError('Expected a valid IANA timezone.') from None
        return value

    def validate(self, data):
        start, end = data.get('start_date'), data.get('end_date')
        if bool(start) != bool(end):
            raise serializers.ValidationError('Supply both start_date and end_date.')
        if start and (end < start or (end - start).days >= 93 or end.year == 9999):
            raise serializers.ValidationError('Date range must contain 1 to 93 inclusive days and end before year 9999.')
        return data


class CreateRecall(StrictSerializer):
    request_id = serializers.UUIDField()
    scope_type = serializers.ChoiceField(choices=['all', 'subject', 'concept'], default='all')
    scope_id = serializers.UUIDField(required=False)
    size = serializers.IntegerField(min_value=1, required=False)

    def validate(self, data):
        if (data['scope_type'] == 'all') == ('scope_id' in data):
            raise serializers.ValidationError('Provide scope_id only for subject or concept scopes.')
        data.setdefault('size', settings.PRACTICE_DEFAULT_SIZE)
        if data['size'] > settings.PRACTICE_MAX_SIZE:
            raise serializers.ValidationError({'size': 'Session size exceeds the configured maximum.'})
        return data


class RecallStateSerializer(serializers.ModelSerializer):
    concept_id = serializers.UUIDField(read_only=True)
    concept_title = serializers.CharField(source='concept.title', read_only=True)
    subject = serializers.SerializerMethodField()
    topic = serializers.SerializerMethodField()

    def get_subject(self, obj):
        subject = obj.concept.topic.subject
        return {'id': str(subject.pk), 'title': subject.title}

    def get_topic(self, obj):
        topic = obj.concept.topic
        return {'id': str(topic.pk), 'title': topic.title}

    class Meta:
        model = RecallState
        fields = ['id', 'concept_id', 'concept_title', 'subject', 'topic', 'state', 'step',
                  'difficulty', 'stability', 'last_reviewed_at', 'next_review_at', 'last_rating',
                  'review_count', 'lapse_count', 'scheduler_version']
        read_only_fields = fields


class RecallReviewSerializer(serializers.ModelSerializer):
    session_id = serializers.UUIDField(read_only=True)
    concept_id = serializers.UUIDField(source='concept_id_snapshot', read_only=True)

    class Meta:
        model = RecallReview
        fields = ['id', 'session_id', 'concept_id', 'concept_title', 'rating', 'reviewed_at',
                  'previous_due_at', 'next_due_at', 'scheduler_version', 'rating_policy_version', 'evidence']
        read_only_fields = fields
