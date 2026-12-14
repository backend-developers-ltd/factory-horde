from django.urls import path

from .views import (
    CatalogView,
    ChainView,
    InterviewFinishView,
    InterviewMessagesView,
    InterviewOptionImageView,
    InterviewRetryView,
    InterviewView,
    ProjectBuildSiteView,
    ProjectBuildView,
    ProjectChangesView,
    ProjectView,
    ScoreReportView,
    ScoresView,
    SharedBuildArchiveView,
    SharedBuildView,
)

urlpatterns = [
    path("catalog/", CatalogView.as_view(), name="api-catalog"),
    path("chain/", ChainView.as_view(), name="api-chain"),
    path("project/", ProjectView.as_view(), name="api-project"),
    path("project/interview/", InterviewView.as_view(), name="api-interview"),
    path("project/interview/messages/", InterviewMessagesView.as_view(), name="api-interview-messages"),
    path("project/interview/finish/", InterviewFinishView.as_view(), name="api-interview-finish"),
    path("project/interview/retry/", InterviewRetryView.as_view(), name="api-interview-retry"),
    path(
        "project/interview/options/<int:option_id>/image/",
        InterviewOptionImageView.as_view(),
        name="api-interview-option-image",
    ),
    path("project/build/", ProjectBuildView.as_view(), name="api-project-build"),
    path("project/changes/", ProjectChangesView.as_view(), name="api-project-changes"),
    path("project/builds/<uuid:build_id>/site/", ProjectBuildSiteView.as_view(), name="api-project-build-site"),
    path("builds/<str:share_token>/", SharedBuildView.as_view(), name="api-build"),
    path("builds/<str:share_token>/archive/", SharedBuildArchiveView.as_view(), name="api-build-archive"),
    path("scores/", ScoresView.as_view(), name="api-scores"),
    path("scores/reports/", ScoreReportView.as_view(), name="api-score-reports"),
]
