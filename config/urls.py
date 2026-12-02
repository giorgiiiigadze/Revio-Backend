from django.urls import include, path
from rest_framework.routers import SimpleRouter

from sources.views import SourceMaterialViewSet
from knowledge.views import ConceptViewSet, SubjectViewSet, TopicViewSet

router = SimpleRouter()
router.register("sources", SourceMaterialViewSet, basename="source")
router.register("subjects", SubjectViewSet, basename="subject")
router.register("topics", TopicViewSet, basename="topic")
router.register("concepts", ConceptViewSet, basename="concept")

urlpatterns = [path("api/auth/", include("users.urls")), path("api/", include("exercises.urls")), path("api/", include(router.urls))]
