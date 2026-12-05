"""DRF serializers for route optimization requests, responses, and station listings."""

from __future__ import annotations

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.stations.models import FuelStation


@extend_schema_field(
    {
        "oneOf": [
            {"type": "string", "example": "Austin, TX"},
            {
                "type": "object",
                "required": ["lat", "lng"],
                "properties": {
                    "lat": {"type": "number", "format": "double", "example": 30.2672},
                    "lng": {"type": "number", "format": "double", "example": -97.7431},
                },
            },
        ]
    }
)
class LocationInputField(serializers.Field):
    """Accepts either a location string ('Austin, TX' / '30.2672,-97.7431') or {lat, lng} dict."""

    def to_internal_value(self, data):
        if isinstance(data, str):
            cleaned = data.strip()
            if not cleaned:
                raise serializers.ValidationError("Location string cannot be empty.")
            return cleaned
        if isinstance(data, dict):
            if "lat" not in data or "lng" not in data:
                raise serializers.ValidationError(
                    "Coordinate object must include 'lat' and 'lng'."
                )
            try:
                float(data["lat"])
                float(data["lng"])
            except (TypeError, ValueError) as exc:
                raise serializers.ValidationError("'lat' and 'lng' must be numeric.") from exc
            return data
        raise serializers.ValidationError(
            "Provide a US city/address string or a {'lat': ..., 'lng': ...} object."
        )

    def to_representation(self, value):
        return value


class RouteOptimizeRequestSerializer(serializers.Serializer):
    start = LocationInputField(
        help_text=(
            "Required start location within the USA "
            "(e.g. 'Austin, TX', 'New York, NY', or {'lat': 30.2672, 'lng': -97.7431})."
        ),
    )
    finish = LocationInputField(
        help_text=(
            "Required finish location within the USA "
            "(e.g. 'Chicago, IL', 'Los Angeles, CA', or {'lat': 41.8781, 'lng': -87.6298})."
        ),
    )
    max_range_miles = serializers.FloatField(
        required=False,
        min_value=50.0,
        max_value=2000.0,
        default=500.0,
        help_text="Vehicle maximum range on a full tank in miles (default 500).",
    )
    mpg = serializers.FloatField(
        required=False,
        min_value=1.0,
        max_value=100.0,
        default=10.0,
        help_text="Vehicle fuel economy in miles per gallon (default 10).",
    )
    corridor_radius_miles = serializers.FloatField(
        required=False,
        min_value=1.0,
        max_value=100.0,
        default=15.0,
        help_text="Initial search corridor radius off the route in miles (default 15, auto-widens if sparse).",
    )
    initial_fuel_miles = serializers.FloatField(
        required=False,
        min_value=0.0,
        max_value=2000.0,
        allow_null=True,
        default=None,
        help_text="Optional starting fuel in miles (defaults to full tank = max_range_miles).",
    )


class ResolvedEndpointSerializer(serializers.Serializer):
    label = serializers.CharField()
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()
    resolution_source = serializers.CharField()


class RouteSummarySerializer(serializers.Serializer):
    total_distance_miles = serializers.FloatField()
    estimated_duration_minutes = serializers.FloatField()
    vehicle_max_range_miles = serializers.FloatField()
    vehicle_mpg = serializers.FloatField()
    tank_capacity_gallons = serializers.FloatField()
    total_fuel_stops = serializers.IntegerField()
    total_gallons_consumed = serializers.FloatField()
    gallons_purchased_on_route = serializers.FloatField()
    on_route_fuel_cost_usd = serializers.FloatField()
    starting_tank_gallons_used = serializers.FloatField()
    starting_tank_cost_usd = serializers.FloatField()
    total_fuel_cost_usd = serializers.FloatField()
    weighted_avg_price_per_gallon = serializers.FloatField()
    corridor_avg_price_per_gallon = serializers.FloatField()
    estimated_savings_usd = serializers.FloatField()
    estimated_detour_miles = serializers.FloatField()


class PlannedFuelStopSerializer(serializers.Serializer):
    stop_number = serializers.IntegerField()
    opis_id = serializers.IntegerField()
    name = serializers.CharField()
    address = serializers.CharField()
    city = serializers.CharField()
    state = serializers.CharField()
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()
    milepost_miles = serializers.FloatField()
    distance_from_route_miles = serializers.FloatField()
    retail_price_usd = serializers.FloatField()
    gallons_purchased = serializers.FloatField()
    cost_usd = serializers.FloatField()
    fuel_on_arrival_miles = serializers.FloatField()
    fuel_after_fill_miles = serializers.FloatField()
    geocode_source = serializers.CharField()


class GeoJSONGeometrySerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=["Point", "LineString"])
    coordinates = serializers.ListField(child=serializers.JSONField())


class GeoJSONFeatureSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=["Feature"])
    geometry = GeoJSONGeometrySerializer()
    properties = serializers.DictField(child=serializers.JSONField())


class GeoJSONFeatureCollectionSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=["FeatureCollection"])
    features = GeoJSONFeatureSerializer(many=True)


class RouteMetaSerializer(serializers.Serializer):
    routing_provider = serializers.CharField()
    route_cache_hit = serializers.BooleanField()
    external_api_calls = serializers.IntegerField()
    corridor_stations_evaluated = serializers.IntegerField()
    corridor_radius_miles_used = serializers.FloatField()
    processing_time_ms = serializers.FloatField()


class RouteOptimizeResponseSerializer(serializers.Serializer):
    route_id = serializers.CharField()
    start = ResolvedEndpointSerializer()
    finish = ResolvedEndpointSerializer()
    route_summary = RouteSummarySerializer()
    fuel_stops = PlannedFuelStopSerializer(many=True)
    map_preview_url = serializers.URLField()
    map_geojson = GeoJSONFeatureCollectionSerializer()
    meta = RouteMetaSerializer()


class VehicleDefaultsSerializer(serializers.Serializer):
    max_range_miles = serializers.FloatField()
    mpg = serializers.FloatField()


class DatasetStatsSerializer(serializers.Serializer):
    total_unique_stations = serializers.IntegerField()
    geocoded_stations = serializers.IntegerField()
    us_stations = serializers.IntegerField()
    us_places_index = serializers.IntegerField()


class HealthCheckResponseSerializer(serializers.Serializer):
    status = serializers.CharField()
    routing_provider = serializers.CharField()
    vehicle_defaults = VehicleDefaultsSerializer()
    dataset = DatasetStatsSerializer()


class FuelStationSerializer(serializers.ModelSerializer):
    class Meta:
        model = FuelStation
        fields = [
            "opis_id",
            "name",
            "address",
            "city",
            "state",
            "country",
            "retail_price",
            "avg_retail_price",
            "max_retail_price",
            "quote_count",
            "latitude",
            "longitude",
            "geocode_source",
        ]
