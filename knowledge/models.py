import uuid

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower


class SubjectCategory(models.TextChoices):
    BIOLOGY = "biology", "Biology"
    CHEMISTRY = "chemistry", "Chemistry"
    PHYSICS = "physics", "Physics"
    EARTH_SCIENCE = "earth_science", "Earth Science"
    MATHEMATICS = "mathematics", "Mathematics"
    COMPUTER_SCIENCE = "computer_science", "Computer Science"
    HEALTH = "health", "Health"
    HISTORY = "history", "History"
    GEOGRAPHY = "geography", "Geography"
    SOCIAL_SCIENCE = "social_science", "Social Science"
    BUSINESS = "business", "Business"
    LANGUAGES = "languages", "Languages"
    LITERATURE = "literature", "Literature"
    ARTS = "arts", "Arts"
    OTHER = "other", "Other"


class Subject(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subjects")
    title = models.CharField(max_length=255)
    category = models.CharField(max_length=32, choices=SubjectCategory.choices, default=SubjectCategory.OTHER)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title", "id"]
        constraints = [models.UniqueConstraint(Lower("title"), "user", name="subject_user_title_ci_unique")]


class Topic(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="topics")
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title", "id"]
        constraints = [models.UniqueConstraint(Lower("title"), "subject", name="topic_subject_title_ci_unique")]


class Concept(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="concepts")
    title = models.CharField(max_length=255)
    explanation = models.TextField()
    source_materials = models.ManyToManyField("sources.SourceMaterial", related_name="concepts", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title", "id"]
