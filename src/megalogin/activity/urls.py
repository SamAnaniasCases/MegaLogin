from django.urls import path

from . import views

urlpatterns = [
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
