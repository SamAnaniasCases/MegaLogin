from django.urls import path

from . import views

urlpatterns = [
    path("mega/links/add/", views.link_create_view, name="mega_link_create"),
    path(
        "mega/links/<uuid:link_id>/credentials/",
        views.link_credentials_view,
        name="mega_link_credentials",
    ),
    path(
        "mega/links/<uuid:link_id>/remove/",
        views.link_remove_view,
        name="mega_link_remove",
    ),
    path(
        "mega/links/<uuid:link_id>/automation/",
        views.link_automation_view,
        name="mega_link_automation",
    ),
    path(
        "mega/links/<uuid:link_id>/verify/",
        views.link_verify_view,
        name="mega_link_verify",
    ),
]
