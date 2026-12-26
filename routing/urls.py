from django.urls import path

from .views import HealthView, PlacesView, RouteView, route_map

# Each endpoint answers with and without the trailing slash: a POST to /route would
# otherwise be redirected and lose its body.
urlpatterns = [
    path("route/", RouteView.as_view(), name="route"),
    path("route", RouteView.as_view()),
    path("route/map/", route_map, name="route-map"),
    path("route/map", route_map),
    path("places/", PlacesView.as_view(), name="places"),
    path("places", PlacesView.as_view()),
    path("health/", HealthView.as_view(), name="health"),
    path("health", HealthView.as_view()),
]
