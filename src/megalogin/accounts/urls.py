from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("login/", views.login_view, name="login"),
    path("dashboard/", views.dashboard_view, name="dashboard"),
    path("password/change/", views.password_change_view, name="password_change"),
    path("logout/", views.logout_view, name="logout"),
]
