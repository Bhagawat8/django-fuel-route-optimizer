"""Pluggable routing providers (OSRM zero-key default + optional OpenRouteService) with caching."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import polyline as polyline_codec
import requests
from django.conf import settings
from django.core.cache import cache
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from apps.api.exceptions import RoutingProviderError
from apps.routing.geocoder import LocationPoint

logger = logging.getLogger(__name__)

METERS_PER_MILE = 1609.344

_HTTP_SESSION: requests.Session | None = None


def _get_http_session() -> requests.Session:
    """Return a shared HTTP session with TCP/TLS keep-alive pooling and transient retries."""
    global _HTTP_SESSION
    if _HTTP_SESSION is None:
        session = requests.Session()
        retry = Retry(
            total=2,
            backoff_factor=0.3,
            status_forcelist=(429, 502, 503, 504),
            allowed_methods=frozenset({"GET", "POST"}),
        )
        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20, max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _HTTP_SESSION = session
    return _HTTP_SESSION


@dataclass(frozen=True, slots=True)
class RouteResult:
    distance_miles: float
    duration_minutes: float
    coordinates_lng_lat: list[tuple[float, float]]
    provider_name: str
    cache_hit: bool
    external_calls: int


class RoutingProvider(Protocol):
    name: str

    def fetch_route(self, start: LocationPoint, finish: LocationPoint) -> RouteResult:
        ...


class OSRMProvider:
    """Free, zero-API-key OSRM driving route provider (1 HTTP call per uncached route)."""

    name = "osrm"

    def fetch_route(self, start: LocationPoint, finish: LocationPoint) -> RouteResult:
        base_url = settings.FUEL_ROUTER["OSRM_BASE_URL"].rstrip("/")
        url = (
            f"{base_url}/route/v1/driving/"
            f"{start.longitude:.6f},{start.latitude:.6f};"
            f"{finish.longitude:.6f},{finish.latitude:.6f}"
        )
        try:
            resp = _get_http_session().get(
                url,
                params={
                    "overview": "full",
                    "geometries": "polyline",
                    "steps": "false",
                },
                timeout=settings.FUEL_ROUTER["REQUEST_TIMEOUT_SECONDS"],
            )
            resp.raise_for_status()
            payload = resp.json()
        except requests.RequestException as exc:
            raise RoutingProviderError(
                "Failed to fetch route from OSRM routing service.",
                details={"provider": self.name, "reason": str(exc)},
            ) from exc

        routes = payload.get("routes") or []
        if payload.get("code") != "Ok" or not routes:
            raise RoutingProviderError(
                "OSRM could not find a drivable route between the specified US locations.",
                details={"provider": self.name, "osrm_code": payload.get("code")},
            )

        best = routes[0]
        raw_geom = best["geometry"]
        if isinstance(raw_geom, str):
            # polyline.decode returns (lat, lng); convert to GeoJSON order (lng, lat)
            coords = [(lng, lat) for lat, lng in polyline_codec.decode(raw_geom)]
        else:
            coords = [(float(c[0]), float(c[1])) for c in raw_geom["coordinates"]]
        distance_miles = float(best["distance"]) / METERS_PER_MILE
        duration_minutes = float(best["duration"]) / 60.0

        return RouteResult(
            distance_miles=round(distance_miles, 2),
            duration_minutes=round(duration_minutes, 1),
            coordinates_lng_lat=coords,
            provider_name=self.name,
            cache_hit=False,
            external_calls=1,
        )


class OpenRouteServiceProvider:
    """Optional OpenRouteService driving route provider (requires ORS_API_KEY)."""

    name = "openrouteservice"

    def fetch_route(self, start: LocationPoint, finish: LocationPoint) -> RouteResult:
        api_key = settings.FUEL_ROUTER["ORS_API_KEY"]
        if not api_key:
            raise RoutingProviderError(
                "OpenRouteService selected but ORS_API_KEY is not configured."
            )
        try:
            resp = _get_http_session().post(
                "https://api.openrouteservice.org/v2/directions/driving-car/geojson",
                json={
                    "coordinates": [
                        [start.longitude, start.latitude],
                        [finish.longitude, finish.latitude],
                    ]
                },
                headers={"Authorization": api_key, "Content-Type": "application/json"},
                timeout=settings.FUEL_ROUTER["REQUEST_TIMEOUT_SECONDS"],
            )
            resp.raise_for_status()
            payload = resp.json()
        except requests.RequestException as exc:
            raise RoutingProviderError(
                "Failed to fetch route from OpenRouteService.",
                details={"provider": self.name, "reason": str(exc)},
            ) from exc

        features = payload.get("features") or []
        if not features:
            raise RoutingProviderError(
                "OpenRouteService returned no route between these locations."
            )

        feat = features[0]
        summary = feat["properties"]["summary"]
        coords = [(float(c[0]), float(c[1])) for c in feat["geometry"]["coordinates"]]
        return RouteResult(
            distance_miles=round(float(summary["distance"]) / METERS_PER_MILE, 2),
            duration_minutes=round(float(summary["duration"]) / 60.0, 1),
            coordinates_lng_lat=coords,
            provider_name=self.name,
            cache_hit=False,
            external_calls=1,
        )


def get_active_provider() -> RoutingProvider:
    if settings.FUEL_ROUTER["ROUTING_PROVIDER"] == "ors" and settings.FUEL_ROUTER["ORS_API_KEY"]:
        return OpenRouteServiceProvider()
    return OSRMProvider()


def get_cached_route(start: LocationPoint, finish: LocationPoint) -> RouteResult:
    """Return a cached route or invoke the active routing provider exactly once."""
    if (
        abs(start.latitude - finish.latitude) < 1e-5
        and abs(start.longitude - finish.longitude) < 1e-5
    ):
        return RouteResult(
            distance_miles=0.0,
            duration_minutes=0.0,
            coordinates_lng_lat=[
                (start.longitude, start.latitude),
                (finish.longitude, finish.latitude),
            ],
            provider_name="direct",
            cache_hit=True,
            external_calls=0,
        )

    provider = get_active_provider()
    cache_key = (
        f"route:{provider.name}:"
        f"{start.latitude:.4f},{start.longitude:.4f}:"
        f"{finish.latitude:.4f},{finish.longitude:.4f}"
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return RouteResult(
            distance_miles=cached["distance_miles"],
            duration_minutes=cached["duration_minutes"],
            coordinates_lng_lat=cached["coordinates_lng_lat"],
            provider_name=cached["provider_name"],
            cache_hit=True,
            external_calls=0,
        )

    result = provider.fetch_route(start, finish)
    cache.set(
        cache_key,
        {
            "distance_miles": result.distance_miles,
            "duration_minutes": result.duration_minutes,
            "coordinates_lng_lat": result.coordinates_lng_lat,
            "provider_name": result.provider_name,
        },
    )
    return result
