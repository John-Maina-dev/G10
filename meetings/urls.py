"""URL routing for G-10 Meetings & Notices."""

from django.urls import path

from meetings import views

app_name = "meetings"

urlpatterns = [
    path("", views.MeetingListView.as_view(), name="list"),
    path("schedule/", views.MeetingScheduleView.as_view(), name="schedule"),
    path("<int:pk>/", views.MeetingDetailView.as_view(), name="detail"),
    path("<int:pk>/send-notice/", views.MeetingSendNoticeView.as_view(), name="send_notice"),
    path("<int:pk>/minutes/", views.MeetingRecordMinutesView.as_view(), name="record_minutes"),
    path("<int:pk>/confirm-minutes/", views.MeetingConfirmMinutesView.as_view(), name="confirm_minutes"),
    path("<int:pk>/agenda/<int:item_pk>/", views.MeetingAgendaItemUpdateView.as_view(), name="update_agenda_item"),
    path("<int:pk>/attendance/", views.MeetingAttendanceRecordView.as_view(), name="record_attendance"),
]

