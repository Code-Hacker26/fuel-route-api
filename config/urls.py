from django.urls import include, path

from routing.views import home

urlpatterns = [
    path("", home, name="home"),
    path("api/v1/", include("routing.urls")),
]
