from django.urls import path

from .views import (
    FuelStationListView,
    HealthCheckView,
    RouteOptimizeView,
    route_preview_view,
)

urlpatterns = [
    path("health/", HealthCheckView.as_view(), name="health-check"),
    path("routes/optimize/", RouteOptimizeView.as_view(), name="route-optimize"),
    path("routes/preview/<str:route_id>/", route_preview_view, name="route-preview"),
    path("stations/", FuelStationListView.as_view(), name="station-list"),
]
