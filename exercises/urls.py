from django.urls import path
from exercises.views import ExerciseDetail, ExerciseList, ExerciseGenerate, ExerciseGenerateMore, GeneratedAnswers
from exercises.home_views import HomeCatalog, HomeProgress
urlpatterns = [
    path('home/catalog/', HomeCatalog.as_view(), name='home-catalog'),
    path('home/progress/', HomeProgress.as_view(), name='home-progress'),
    path('exercises/<uuid:pk>/', ExerciseDetail.as_view(), name='exercise-detail'),
    path('concepts/<uuid:concept_id>/exercises/', ExerciseList.as_view(), name='concept-exercises'),
    path('sources/<uuid:source_id>/exercises/', ExerciseList.as_view(), name='source-exercises'),
    path('sources/<uuid:source_id>/exercises/answers/', GeneratedAnswers.as_view(), name='source-exercise-answers'),
    path('sources/<uuid:source_id>/exercises/generate/', ExerciseGenerate.as_view(), name='source-exercise-generate'),
    path('sources/<uuid:source_id>/exercises/generate-more/', ExerciseGenerateMore.as_view(), name='source-exercise-generate-more'),
]
