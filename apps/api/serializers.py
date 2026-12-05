"""DRF serializers for route optimization requests, responses, and station listings."""

from __future__ import annotations

from rest_framework import serializers

from apps.stations.models import FuelStation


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
