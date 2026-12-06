from django.urls import path
from . import views

urlpatterns = [
    path('recalls/summary/', views.Summary.as_view(), name='recall-summary'),
    path('recalls/due/', views.Due.as_view(), name='recall-due'),
    path('recalls/upcoming/', views.Upcoming.as_view(), name='recall-upcoming'),
    path('recalls/schedule/', views.Schedule.as_view(), name='recall-schedule'),
    path('recalls/sessions/', views.Sessions.as_view(), name='recall-sessions'),
    path('concepts/<uuid:concept_id>/recall/', views.ConceptRecall.as_view(), name='concept-recall'),
    path('concepts/<uuid:concept_id>/recall/history/', views.ConceptHistory.as_view(), name='concept-recall-history'),
]
