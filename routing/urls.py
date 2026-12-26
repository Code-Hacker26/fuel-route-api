from django.urls import path

from .views import HealthView, PlacesView, RouteMapView, RouteView

urlpatterns = [
    path("route/", RouteView.as_view(), name="route"),
    path("route/map/", RouteMapView.as_view(), name="route-map"),
    path("places/", PlacesView.as_view(), name="places"),
    path("health/", HealthView.as_view(), name="health"),
]
