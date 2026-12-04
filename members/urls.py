"""URL configuration for the members application."""

from django.urls import path

from members import views

app_name = "members"

urlpatterns = [
    path("", views.MemberListView.as_view(), name="list"),
    path("add/", views.MemberCreateView.as_view(), name="create"),
    path("bulk-delete/", views.MemberBulkDeleteView.as_view(), name="bulk_delete"),
    path("deletion-history/", views.MemberDeletionHistoryView.as_view(), name="deletion_history"),
    path("<int:pk>/", views.MemberDetailView.as_view(), name="detail"),
    path("<int:pk>/edit/", views.MemberUpdateView.as_view(), name="update"),
    path("<int:pk>/delete/", views.MemberDeleteView.as_view(), name="delete"),
    path("<int:pk>/archive/", views.MemberArchiveView.as_view(), name="archive"),
    path("<int:pk>/purge/", views.MemberPurgeView.as_view(), name="purge"),
    path("<int:pk>/restore/", views.MemberRestoreView.as_view(), name="restore"),
    path("<int:pk>/statement/", views.MemberStatementPlaceholderView.as_view(), name="statement"),
    path(
        "<int:member_pk>/next-of-kin/add/",
        views.NextOfKinCreateView.as_view(),
        name="nok_create",
    ),
    path(
        "<int:member_pk>/next-of-kin/<int:pk>/edit/",
        views.NextOfKinUpdateView.as_view(),
        name="nok_update",
    ),
    path(
        "<int:member_pk>/next-of-kin/<int:pk>/delete/",
        views.NextOfKinDeleteView.as_view(),
        name="nok_delete",
    ),
]

