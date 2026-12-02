from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from .models import SourceMaterial
from .validators import validate_source


class SourceMaterialSerializer(serializers.ModelSerializer):
    file = serializers.FileField(write_only=True, required=False)

    error_message = serializers.SerializerMethodField()

    def get_error_message(self, obj):
        # Legacy or manually stored provider errors are never exposed.
        if obj.status != "failed":
            return ""
        return "Processing failed. Please retry or revise the source material."

    def get_fields(self):
        fields = super().get_fields()
        if getattr(self.context.get("view"), "action", None) != "retrieve":
            fields.pop("error_message", None)
        return fields

    class Meta:
        model = SourceMaterial
        fields = ("id", "title", "source_type", "raw_text", "file", "url", "extracted_text", "status", "knowledge_generated", "exercise_status", "error_message", "created_at", "updated_at")
        read_only_fields = ("id", "extracted_text", "status", "knowledge_generated", "exercise_status", "error_message", "created_at", "updated_at")

    def validate(self, attrs):
        try:
            validate_source(attrs.get("source_type"), attrs.get("raw_text", ""), attrs.get("file"), attrs.get("url", ""))
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict if hasattr(exc, "message_dict") else {"non_field_errors": exc.messages}) from exc
        return attrs
