from django.urls import path

from . import views

urlpatterns = [
    path("backups/", views.backups, name="backups"),
    path("backups/now/", views.back_up_now, name="back_up_now"),
    path("schedule/transition/", views.calendar_transition, name="calendar_transition"),
    path("activity/", views.activity_history_view, name="activity_history"),
    path(
        "mega/links/<uuid:link_id>/schedule/",
        views.link_schedule_view,
        name="mega_link_schedule",
    ),
    path(
        "mega/links/<uuid:link_id>/schedule/enable/",
        views.link_schedule_enable_view,
        name="mega_link_schedule_enable",
    ),
    path(
        "mega/links/<uuid:link_id>/schedule/disable/",
        views.link_schedule_disable_view,
        name="mega_link_schedule_disable",
    ),
    path(
        "mega/links/<uuid:link_id>/test/",
        views.link_manual_test_view,
        name="mega_link_test",
    ),
]
