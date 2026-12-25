from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from ai.exceptions import SOURCE_EVIDENCE_ERROR
from exercises.types import ALL_TYPES, supported_types

from .models import SourceMaterial
from .validators import validate_source


class SourceMaterialSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True, required=False)

    error_message = serializers.SerializerMethodField()
    can_generate_more_exercises = serializers.SerializerMethodField()
    additional_exercises_pending = serializers.BooleanField(read_only=True)

    def get_can_generate_more_exercises(self, obj):
        request = self.context.get('request')
        return bool(request and settings.STRUCTURED_EXERCISES_ENABLED and supported_types(request) == ALL_TYPES
                    and obj.exercise_status == 'completed' and not obj.structured_exercises_checked
                    and not obj.additional_exercises_pending)

    def get_error_message(self, obj):
        # Legacy or manually stored provider errors are never exposed.
        if obj.status != "failed":
            return ""
        if obj.error_message == SOURCE_EVIDENCE_ERROR:
            return 'Revio couldn’t find enough supporting facts in these study notes. You can retry or use a learning prompt.'
        return "Processing failed. Please retry or revise the source material."

    def get_fields(self):
        fields = super().get_fields()
        if getattr(self.context.get("view"), "action", None) != "retrieve":
            fields.pop("error_message", None)
        return fields

    class Meta:
        model = SourceMaterial
        fields = ("id", "title", "source_type", "raw_text", "file", "url", "extracted_text", "status", "knowledge_generated", "exercise_status", "can_generate_more_exercises", "additional_exercises_pending", "error_message", "created_at", "updated_at")
        read_only_fields = ("id", "extracted_text", "status", "knowledge_generated", "exercise_status", "error_message", "created_at", "updated_at")

    def validate(self, attrs):
        try:
            validate_source(attrs.get("source_type"), attrs.get("raw_text", ""), attrs.get("file"), attrs.get("url", ""))
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict if hasattr(exc, "message_dict") else {"non_field_errors": exc.messages}) from exc
        return attrs
