from django.urls import path
from exercises.views import ExerciseDetail, ExerciseList, ExerciseGenerate
urlpatterns = [
    path('exercises/<uuid:pk>/', ExerciseDetail.as_view(), name='exercise-detail'),
    path('concepts/<uuid:concept_id>/exercises/', ExerciseList.as_view(), name='concept-exercises'),
    path('sources/<uuid:source_id>/exercises/', ExerciseList.as_view(), name='source-exercises'),
    path('sources/<uuid:source_id>/exercises/generate/', ExerciseGenerate.as_view(), name='source-exercise-generate'),
]
