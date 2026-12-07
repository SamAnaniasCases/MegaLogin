from django.urls import include, path

urlpatterns = [
    path("", include("megalogin.accounts.urls")),
    path("", include("megalogin.mega.urls")),
    path("", include("megalogin.activity.urls")),
]
