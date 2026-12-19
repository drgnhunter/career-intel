from django.urls import path

from .views import (
    CVUploadView,
    CVAnalysisDetailView,
    CVTopLinkedInJobsMatchView,
)

urlpatterns = [
    path("upload/", CVUploadView.as_view(), name="cv-upload"),
    path("<int:pk>/", CVAnalysisDetailView.as_view(), name="cv-analysis-detail"),
    path(
        "<int:pk>/job-match/",
        CVTopLinkedInJobsMatchView.as_view(),
        name="cv-top-linkedin-jobs-match",
    ),
]
