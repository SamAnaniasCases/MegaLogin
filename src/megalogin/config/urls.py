from django.http import HttpResponseForbidden
from django.urls import path
from django.views.generic import TemplateView


def dashboard(request):
    return HttpResponseForbidden("Private access is closed.", content_type="text/plain")


urlpatterns = [
    path("", TemplateView.as_view(template_name="home.html"), name="home"),
    path("dashboard/", dashboard, name="dashboard"),
]
