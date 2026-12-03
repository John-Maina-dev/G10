"""URL routing for G-10 Reports, PDF/Excel Exports & Reminder Engine."""

from django.urls import path

from reports import views

app_name = "reports"

urlpatterns = [
    path("", views.ReportsHubView.as_view(), name="hub"),
    path("reminders/run/", views.RunConstitutionalRemindersView.as_view(), name="run_reminders"),
    path(
        "member-statement/<int:pk>/",
        views.MemberStatementReportView.as_view(),
        name="member_statement",
    ),
    path("group-summary/", views.GroupSummaryReportView.as_view(), name="group_summary"),
    path("arrears/", views.ArrearsReportView.as_view(), name="arrears"),
    path("loan-portfolio/", views.LoanPortfolioReportView.as_view(), name="loan_portfolio"),
    path("meetings/", views.UpcomingMeetingsReportView.as_view(), name="upcoming_meetings"),
    path("dividends/", views.DividendsReportView.as_view(), name="dividends"),
    path("audits/", views.AuditReportsSummaryView.as_view(), name="audits"),
]

