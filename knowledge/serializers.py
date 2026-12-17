from rest_framework import serializers

from .models import Concept, Subject, Topic


class SubjectSummarySerializer(serializers.ModelSerializer):
    illustration_key = serializers.CharField(source="category", read_only=True)

    class Meta:
        model = Subject
        fields = ("id", "title", "illustration_key")
        read_only_fields = fields


class SubjectSerializer(SubjectSummarySerializer):
    class Meta(SubjectSummarySerializer.Meta):
        fields = (*SubjectSummarySerializer.Meta.fields, "description", "created_at", "updated_at")
        read_only_fields = fields


class TopicSerializer(serializers.ModelSerializer):
    class Meta:
        model = Topic
        fields = ("id", "subject", "title", "description", "created_at", "updated_at")
        read_only_fields = fields


class ConceptSerializer(serializers.ModelSerializer):
    subject = SubjectSummarySerializer(source="topic.subject", read_only=True)

    class Meta:
        model = Concept
        fields = ("id", "topic", "subject", "title", "explanation", "source_materials", "created_at", "updated_at")
        read_only_fields = fields
