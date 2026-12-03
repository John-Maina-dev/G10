"""URL configuration for the loans application."""

from django.urls import path

from loans import views

app_name = "loans"

urlpatterns = [
    path("", views.LoanListView.as_view(), name="list"),
    path("apply/", views.LoanApplyView.as_view(), name="apply"),
    path("assess-penalties/", views.AssessLoanPenaltiesView.as_view(), name="assess_penalties"),
    path("<int:pk>/", views.LoanDetailView.as_view(), name="detail"),
    path("<int:pk>/submit/", views.LoanSubmitView.as_view(), name="submit"),
    path("<int:pk>/open-voting/", views.LoanOpenVotingView.as_view(), name="open_voting"),
    path("<int:pk>/collateral/add/", views.LoanCollateralCreateView.as_view(), name="collateral_add"),
    path(
        "<int:pk>/collateral/<int:col_pk>/verify/",
        views.LoanCollateralVerifyView.as_view(),
        name="collateral_verify",
    ),
    path("<int:pk>/vote/", views.LoanVoteView.as_view(), name="vote"),
    path("<int:pk>/disburse/", views.LoanDisburseView.as_view(), name="disburse"),
    path("<int:pk>/activate/", views.LoanActivateView.as_view(), name="activate"),
    path("<int:pk>/repay/", views.LoanRepaymentCreateView.as_view(), name="repay"),
    path(
        "members/<int:member_pk>/statement/",
        views.MemberLoanStatementView.as_view(),
        name="member_statement",
    ),
]
