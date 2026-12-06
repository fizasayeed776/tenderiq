from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from . import views

router = DefaultRouter()
router.register("rfps", views.RfpViewSet, basename="rfp")
router.register("library", views.LibraryViewSet, basename="library")

urlpatterns = [
    path("auth/login/", TokenObtainPairView.as_view()),
    path("auth/refresh/", TokenRefreshView.as_view()),
    path("auth/register/", views.RegisterView.as_view()),
    path("auth/config/", views.AuthConfigView.as_view()),
    path("auth/me/", views.MeView.as_view()),
    path("auth/password/", views.PasswordChangeView.as_view()),
    path("auth/workspace/", views.WorkspaceView.as_view()),
    path("auth/workspace/members/<int:user_id>/", views.WorkspaceMemberView.as_view()),
    path("auth/workspace/leave/", views.WorkspaceLeaveView.as_view()),
    path("auth/workspace/transfer/", views.WorkspaceTransferView.as_view()),
    path("dashboard/", views.DashboardView.as_view()),
    path("requirements/<int:pk>/", views.RequirementUpdate.as_view()),
    path("proposals/<int:pk>/", views.ProposalDetail.as_view()),
    path("proposals/<int:pk>/export/", views.ProposalExport.as_view()),
    path("rfps/<int:pk>/file/", views.RfpFileDownload.as_view()),
    path("library/<int:pk>/file/", views.LibraryFileDownload.as_view()),
    path("sections/<int:pk>/", views.SectionUpdate.as_view()),
    path("notifications/", views.NotificationList.as_view()),
    path("notifications/read/", views.NotificationRead.as_view()),
    path("", include(router.urls)),
]
