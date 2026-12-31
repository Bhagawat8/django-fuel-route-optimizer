"""End-to-end orchestration service for fuel-optimal US route planning."""

from __future__ import annotations

import copy
import hashlib
import logging
import time

from django.conf import settings
from django.core.cache import cache

from apps.api.exceptions import UnreachableRouteError
from apps.optimizer.engine import OptimizationResult, optimize_fuel_stops
from apps.routing.geocoder import LocationPoint, resolve_us_location
from apps.routing.geometry import (
    compute_cumulative_miles,
    project_stations_onto_route,
    simplify_polyline,
)
from apps.routing.providers import RouteResult, get_cached_route
from apps.stations.services import get_station_arrays

logger = logging.getLogger(__name__)


def build_route_geojson(
    start: LocationPoint,
    finish: LocationPoint,
    route: RouteResult,
    optimization: OptimizationResult,
    *,
    simplify: bool = True,
) -> dict:
    """Build a standards-compliant GeoJSON FeatureCollection for route + fuel stops."""
    line_coords = (
        simplify_polyline(route.coordinates_lng_lat)
        if simplify
        else [(round(lng, 5), round(lat, 5)) for lng, lat in route.coordinates_lng_lat]
    )
    features: list[dict] = [
        {
            "type": "Feature",
            "geometry": {
                "type": "LineString",
                "coordinates": [[lng, lat] for lng, lat in line_coords],
            },
            "properties": {
                "feature_type": "route",
                "start": start.label,
                "finish": finish.label,
                "distance_miles": route.distance_miles,
                "duration_minutes": route.duration_minutes,
                "stroke": "#2563eb",
                "stroke-width": 4,
            },
        },
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [start.longitude, start.latitude],
            },
            "properties": {
                "feature_type": "start",
                "label": start.label,
                "marker-color": "#16a34a",
                "marker-symbol": "warehouse",
            },
        },
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [finish.longitude, finish.latitude],
            },
            "properties": {
                "feature_type": "finish",
                "label": finish.label,
                "marker-color": "#dc2626",
                "marker-symbol": "flag",
            },
        },
    ]

    for stop in optimization.fuel_stops:
        st = stop.station
        features.append(
            {
                "type": "Feature",
                "geometry": {
                    "type": "Point",
                    "coordinates": [st.longitude, st.latitude],
                },
                "properties": {
                    "feature_type": "fuel_stop",
                    "stop_number": stop.stop_number,
                    "opis_id": st.opis_id,
                    "name": st.name,
                    "address": st.address,
                    "city": st.city,
                    "state": st.state,
                    "retail_price_usd": st.retail_price,
                    "gallons_purchased": stop.gallons_purchased,
                    "cost_usd": stop.cost_usd,
                    "milepost_miles": st.milepost_miles,
                    "distance_from_route_miles": st.distance_from_route_miles,
                    "marker-color": "#f59e0b",
                    "marker-symbol": "fuel",
                },
            }
        )

    return {
        "type": "FeatureCollection",
        "features": features,
    }


def _optimize_with_widening_radius(
    route,
    cum_miles,
    stations,
    *,
    eff_radius: float,
    eff_max_range: float,
    eff_mpg: float,
    initial_fuel_miles: float | None,
) -> tuple[OptimizationResult, float, int]:
    """Run corridor projection + optimizer, widening the search radius across sparse gaps."""
    candidate_radii = [eff_radius, *(r for r in (30.0, 50.0, 75.0) if r > eff_radius)]
    last_error: UnreachableRouteError | None = None
    for radius in candidate_radii:
        corridor = project_stations_onto_route(
            route.coordinates_lng_lat,
            cum_miles,
            stations,
            max_corridor_miles=radius,
        )
        try:
            optimization = optimize_fuel_stops(
                route.distance_miles,
                corridor,
                max_range_miles=eff_max_range,
                mpg=eff_mpg,
                initial_fuel_miles=initial_fuel_miles,
            )
            return optimization, radius, len(corridor)
        except UnreachableRouteError as exc:
            last_error = exc
    assert last_error is not None
    raise last_error


def _build_route_response_payload(
    *,
    route_id: str,
    start_point,
    finish_point,
    route,
    optimization: OptimizationResult,
    map_geojson: dict,
    preview_url: str,
    external_calls_total: int,
    corridor_count: int,
    used_radius: float,
    elapsed_ms: float,
) -> dict:
    """Serialize the complete route optimization response matching OpenAPI schemas."""
    return {
        "route_id": route_id,
        "start": {
            "label": start_point.label,
            "latitude": round(start_point.latitude, 6),
            "longitude": round(start_point.longitude, 6),
            "resolution_source": start_point.source,
        },
        "finish": {
            "label": finish_point.label,
            "latitude": round(finish_point.latitude, 6),
            "longitude": round(finish_point.longitude, 6),
            "resolution_source": finish_point.source,
        },
        "route_summary": {
            "total_distance_miles": optimization.total_distance_miles,
            "estimated_duration_minutes": route.duration_minutes,
            "vehicle_max_range_miles": optimization.vehicle_max_range_miles,
            "vehicle_mpg": optimization.vehicle_mpg,
            "tank_capacity_gallons": round(optimization.vehicle_max_range_miles / optimization.vehicle_mpg, 2),
            "total_fuel_stops": len(optimization.fuel_stops),
            "total_gallons_consumed": optimization.total_gallons_consumed,
            "gallons_purchased_on_route": optimization.gallons_purchased_on_route,
            "on_route_fuel_cost_usd": optimization.on_route_fuel_cost_usd,
            "starting_tank_gallons_used": optimization.starting_tank_gallons_used,
            "starting_tank_cost_usd": optimization.starting_tank_cost_usd,
            "total_fuel_cost_usd": optimization.total_fuel_cost_usd,
            "weighted_avg_price_per_gallon": optimization.weighted_avg_price_per_gallon,
            "corridor_avg_price_per_gallon": optimization.corridor_avg_price_per_gallon,
            "estimated_savings_usd": optimization.estimated_savings_usd,
            "estimated_detour_miles": optimization.estimated_detour_miles,
        },
        "fuel_stops": [
            {
                "stop_number": s.stop_number,
                "opis_id": s.station.opis_id,
                "name": s.station.name,
                "address": s.station.address,
                "city": s.station.city,
                "state": s.station.state,
                "latitude": round(s.station.latitude, 6),
                "longitude": round(s.station.longitude, 6),
                "milepost_miles": s.station.milepost_miles,
                "distance_from_route_miles": s.station.distance_from_route_miles,
                "retail_price_usd": s.station.retail_price,
                "gallons_purchased": s.gallons_purchased,
                "cost_usd": s.cost_usd,
                "fuel_on_arrival_miles": s.fuel_on_arrival_miles,
                "fuel_after_fill_miles": s.fuel_after_fill_miles,
                "geocode_source": s.station.geocode_source,
            }
            for s in optimization.fuel_stops
        ],
        "map_preview_url": preview_url,
        "map_geojson": map_geojson,
        "meta": {
            "routing_provider": route.provider_name,
            "route_cache_hit": route.cache_hit,
            "external_api_calls": external_calls_total,
            "corridor_stations_evaluated": corridor_count,
            "corridor_radius_miles_used": used_radius,
            "processing_time_ms": elapsed_ms,
        },
    }


def plan_optimal_fuel_route(
    *,
    start_input: str | dict,
    finish_input: str | dict,
    max_range_miles: float | None = None,
    mpg: float | None = None,
    corridor_radius_miles: float | None = None,
    initial_fuel_miles: float | None = None,
    preview_base_url: str = "",
) -> dict:
    """Resolve locations, fetch route (<=1 external call), optimize fuel stops, and assemble response."""
    t0 = time.perf_counter()

    cfg = settings.FUEL_ROUTER
    eff_max_range = max_range_miles if max_range_miles is not None else cfg["VEHICLE_MAX_RANGE_MILES"]
    eff_mpg = mpg if mpg is not None else cfg["VEHICLE_MPG"]
    eff_radius = (
        corridor_radius_miles
        if corridor_radius_miles is not None
        else cfg["DEFAULT_CORRIDOR_RADIUS_MILES"]
    )

    start_point, start_geo_calls = resolve_us_location(start_input)
    finish_point, finish_geo_calls = resolve_us_location(finish_input)

    plan_key_raw = (
        f"{cfg['ROUTING_PROVIDER']}:{start_point.latitude:.4f},{start_point.longitude:.4f}->"
        f"{finish_point.latitude:.4f},{finish_point.longitude:.4f}:"
        f"{eff_max_range}:{eff_mpg}:{eff_radius}:{initial_fuel_miles}"
    )
    plan_cache_key = "plan:" + hashlib.sha256(plan_key_raw.encode("utf-8")).hexdigest()[:24]
    cached_plan = cache.get(plan_cache_key)
    if cached_plan is not None:
        payload = copy.deepcopy(cached_plan)
        preview_path = f"/api/v1/routes/preview/{payload['route_id']}/"
        payload["map_preview_url"] = (
            f"{preview_base_url.rstrip('/')}{preview_path}"
            if preview_base_url
            else preview_path
        )
        payload["meta"]["route_cache_hit"] = True
        payload["meta"]["external_api_calls"] = start_geo_calls + finish_geo_calls
        payload["meta"]["processing_time_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        cache.set(f"preview:{payload['route_id']}", payload)
        return payload

    route = get_cached_route(start_point, finish_point)
    cum_miles = compute_cumulative_miles(route.coordinates_lng_lat)
    stations = get_station_arrays(include_canada=False)
    optimization, used_radius, corridor_count = _optimize_with_widening_radius(
        route,
        cum_miles,
        stations,
        eff_radius=eff_radius,
        eff_max_range=eff_max_range,
        eff_mpg=eff_mpg,
        initial_fuel_miles=initial_fuel_miles,
    )

    map_geojson = build_route_geojson(start_point, finish_point, route, optimization)
    route_id = hashlib.sha256(
        f"{start_point.latitude:.4f},{start_point.longitude:.4f}->"
        f"{finish_point.latitude:.4f},{finish_point.longitude:.4f}:"
        f"{eff_max_range}:{eff_mpg}:{used_radius}:{initial_fuel_miles}".encode()
    ).hexdigest()[:16]
    preview_path = f"/api/v1/routes/preview/{route_id}/"
    preview_url = f"{preview_base_url.rstrip('/')}{preview_path}" if preview_base_url else preview_path
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    external_calls_total = start_geo_calls + finish_geo_calls + route.external_calls

    response_payload = _build_route_response_payload(
        route_id=route_id,
        start_point=start_point,
        finish_point=finish_point,
        route=route,
        optimization=optimization,
        map_geojson=map_geojson,
        preview_url=preview_url,
        external_calls_total=external_calls_total,
        corridor_count=corridor_count,
        used_radius=used_radius,
        elapsed_ms=elapsed_ms,
    )

    cache.set(plan_cache_key, response_payload)
    cache.set(f"preview:{route_id}", response_payload)
    logger.info(
        "Planned route %s -> %s: %.1f mi, %d stops, $%.2f total, %d ext calls, %.1f ms",
        start_point.label,
        finish_point.label,
        optimization.total_distance_miles,
        len(optimization.fuel_stops),
        optimization.total_fuel_cost_usd,
        external_calls_total,
        elapsed_ms,
    )
    return response_payload
