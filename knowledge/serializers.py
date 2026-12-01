from rest_framework import serializers

from .models import Concept, Subject, Topic


class SubjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Subject
        fields = ("id", "title", "description", "created_at", "updated_at")
        read_only_fields = fields


class TopicSerializer(serializers.ModelSerializer):
    class Meta:
        model = Topic
        fields = ("id", "subject", "title", "description", "created_at", "updated_at")
        read_only_fields = fields


class ConceptSerializer(serializers.ModelSerializer):
    class Meta:
        model = Concept
        fields = ("id", "topic", "title", "explanation", "source_materials", "created_at", "updated_at")
        read_only_fields = fields
