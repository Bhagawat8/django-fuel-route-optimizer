"""REST API views and interactive Leaflet route preview view."""

from __future__ import annotations

from django.conf import settings
from django.core.cache import cache
from django.db.models import Q
from django.http import Http404
from django.shortcuts import render
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.serializers import (
    FuelStationSerializer,
    HealthCheckResponseSerializer,
    RouteOptimizeRequestSerializer,
    RouteOptimizeResponseSerializer,
)
from apps.api.services import plan_optimal_fuel_route
from apps.stations.models import FuelStation, USPlace


class HealthCheckView(APIView):
    """Health & dataset readiness probe."""

    serializer_class = HealthCheckResponseSerializer

    @extend_schema(
        summary="Health check",
        tags=["System"],
        responses={200: HealthCheckResponseSerializer},
    )
    def get(self, request: Request) -> Response:
        total_stations = FuelStation.objects.count()
        geocoded_stations = FuelStation.objects.filter(
            latitude__isnull=False, longitude__isnull=False
        ).count()
        us_stations = FuelStation.objects.filter(country="US").count()
        us_places = USPlace.objects.count()

        return Response(
            {
                "status": "ok" if geocoded_stations > 0 else "degraded",
                "routing_provider": settings.FUEL_ROUTER["ROUTING_PROVIDER"],
                "vehicle_defaults": {
                    "max_range_miles": settings.FUEL_ROUTER["VEHICLE_MAX_RANGE_MILES"],
                    "mpg": settings.FUEL_ROUTER["VEHICLE_MPG"],
                },
                "dataset": {
                    "total_unique_stations": total_stations,
                    "geocoded_stations": geocoded_stations,
                    "us_stations": us_stations,
                    "us_places_index": us_places,
                },
            }
        )


class RouteOptimizeView(APIView):
    """Compute an optimal US driving route, cost-minimized fuel stops, total fuel cost, and map."""

    serializer_class = RouteOptimizeRequestSerializer

    @extend_schema(
        summary="Optimize route and fuel stops (POST)",
        tags=["Routing"],
        request=RouteOptimizeRequestSerializer,
        responses={200: RouteOptimizeResponseSerializer},
        examples=[
            OpenApiExample(
                "Austin, TX to Chicago, IL",
                value={"start": "Austin, TX", "finish": "Chicago, IL"},
                request_only=True,
            ),
            OpenApiExample(
                "New York, NY to Los Angeles, CA (Cross-Country)",
                value={"start": "New York, NY", "finish": "Los Angeles, CA"},
                request_only=True,
            ),
            OpenApiExample(
                "Dallas, TX to Houston, TX (Short <= 500 mi)",
                value={"start": "Dallas, TX", "finish": "Houston, TX"},
                request_only=True,
            ),
            OpenApiExample(
                "Coordinates (Miami, FL to Atlanta, GA)",
                value={
                    "start": {"lat": 25.7617, "lng": -80.1918},
                    "finish": {"lat": 33.7490, "lng": -84.3880},
                },
                request_only=True,
            ),
        ],
    )
    def post(self, request: Request) -> Response:
        serializer = RouteOptimizeRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return self._run_optimization(request, serializer.validated_data)

    @extend_schema(
        summary="Optimize route and fuel stops (GET)",
        tags=["Routing"],
        responses={200: RouteOptimizeResponseSerializer},
        parameters=[
            OpenApiParameter(
                name="start",
                type=str,
                required=True,
                description="Start location within the USA",
                examples=[
                    OpenApiExample("Austin, TX", value="Austin, TX"),
                    OpenApiExample("New York, NY", value="New York, NY"),
                    OpenApiExample("Dallas, TX", value="Dallas, TX"),
                    OpenApiExample("Seattle, WA", value="Seattle, WA"),
                ],
            ),
            OpenApiParameter(
                name="finish",
                type=str,
                required=True,
                description="Finish location within the USA",
                examples=[
                    OpenApiExample("Chicago, IL", value="Chicago, IL"),
                    OpenApiExample("Los Angeles, CA", value="Los Angeles, CA"),
                    OpenApiExample("Houston, TX", value="Houston, TX"),
                    OpenApiExample("Denver, CO", value="Denver, CO"),
                ],
            ),
            OpenApiParameter(name="max_range_miles", type=float, required=False),
            OpenApiParameter(name="mpg", type=float, required=False),
            OpenApiParameter(name="corridor_radius_miles", type=float, required=False),
        ],
    )
    def get(self, request: Request) -> Response:
        serializer = RouteOptimizeRequestSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        return self._run_optimization(request, serializer.validated_data)

    def _run_optimization(self, request: Request, data: dict) -> Response:
        base_url = request.build_absolute_uri("/").rstrip("/")
        result = plan_optimal_fuel_route(
            start_input=data["start"],
            finish_input=data["finish"],
            max_range_miles=data.get("max_range_miles"),
            mpg=data.get("mpg"),
            corridor_radius_miles=data.get("corridor_radius_miles"),
            initial_fuel_miles=data.get("initial_fuel_miles"),
            preview_base_url=base_url,
        )
        return Response(result, status=status.HTTP_200_OK)


class FuelStationListView(generics.ListAPIView):
    """Browse ingested OPIS fuel stations with optional state, city, and text filters."""

    serializer_class = FuelStationSerializer

    @extend_schema(
        summary="List fuel stations",
        tags=["Stations"],
        parameters=[
            OpenApiParameter(
                name="state",
                type=str,
                required=False,
                description="2-letter state/province code",
                examples=[
                    OpenApiExample("Texas", value="TX"),
                    OpenApiExample("Oklahoma", value="OK"),
                    OpenApiExample("California", value="CA"),
                    OpenApiExample("Illinois", value="IL"),
                ],
            ),
            OpenApiParameter(name="city", type=str, required=False),
            OpenApiParameter(
                name="country",
                type=str,
                required=False,
                enum=["US", "CA"],
                description="Country code filter",
            ),
            OpenApiParameter(name="search", type=str, required=False),
        ],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        qs = FuelStation.objects.all()
        state = self.request.query_params.get("state")
        city = self.request.query_params.get("city")
        country = self.request.query_params.get("country")
        search = self.request.query_params.get("search")

        if state:
            qs = qs.filter(state__iexact=state.strip())
        if city:
            qs = qs.filter(city__iexact=city.strip())
        if country:
            qs = qs.filter(country__iexact=country.strip())
        if search:
            term = search.strip()
            qs = qs.filter(
                Q(name__icontains=term)
                | Q(city__icontains=term)
                | Q(address__icontains=term)
            )
        return qs


def route_preview_view(request, route_id: str):
    """Render an interactive Leaflet map for a computed route."""
    payload = cache.get(f"preview:{route_id}")
    if payload is None:
        raise Http404("Route preview expired or not found. Re-run /api/v1/routes/optimize/ first.")

    return render(
        request,
        "api/route_preview.html",
        {
            "route_id": route_id,
            "payload": payload,
        },
    )
