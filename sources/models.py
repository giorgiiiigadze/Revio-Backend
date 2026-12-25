import uuid

from django.conf import settings
from django.db import models

from .storage import private_source_storage, source_upload_path
from .validators import validate_source


class SourceMaterial(models.Model):
    class SourceType(models.TextChoices):
        TEXT = "text", "Text"
        PDF = "pdf", "PDF"
        WEBSITE = "website", "Website"
        YOUTUBE = "youtube", "YouTube"
        PROMPT = "prompt", "Prompt"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="source_materials")
    input_bytes = models.PositiveBigIntegerField(default=0, editable=False)
    title = models.CharField(max_length=255, blank=True)
    source_type = models.CharField(max_length=10, choices=SourceType.choices)
    raw_text = models.TextField(blank=True)
    file = models.FileField(blank=True, storage=private_source_storage, upload_to=source_upload_path)
    url = models.URLField(max_length=2048, blank=True)
    extracted_text = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    error_message = models.TextField(blank=True)
    processing_token = models.UUIDField(null=True, editable=False)
    processing_started_at = models.DateTimeField(null=True, editable=False)
    processing_result = models.JSONField(default=dict, editable=False)
    knowledge_generated = models.BooleanField(default=False, editable=False)
    exercise_status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, editable=False)
    exercise_token = models.UUIDField(null=True, editable=False)
    exercise_started_at = models.DateTimeField(null=True, editable=False)
    structured_exercises_checked = models.BooleanField(default=False, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "-created_at"])]
        constraints = [
            models.CheckConstraint(condition=models.Q(source_type__in=["text", "pdf", "website", "youtube", "prompt"]), name="source_valid_type"),
            models.CheckConstraint(condition=models.Q(status__in=["pending", "processing", "completed", "failed"]), name="source_valid_status"),
        ]

    def clean(self):
        super().clean()
        validate_source(self.source_type, self.raw_text, self.file, self.url)
