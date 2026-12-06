from django.urls import include, path

urlpatterns = [
    path("", include("megalogin.accounts.urls")),
]
