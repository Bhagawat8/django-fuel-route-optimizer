"""Resolve US start/finish locations from coordinates, local USPlace index, or free geocoder."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import asdict, dataclass

import requests
from django.conf import settings
from django.core.cache import cache
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from apps.api.exceptions import LocationResolutionError, NonUSLocationError
from apps.stations.geocoding_utils import (
    CA_PROVINCES,
    US_STATE_NAME_TO_CODE,
    US_STATE_NAMES,
    city_key_variants,
    normalize_text,
)
from apps.stations.models import USPlace

logger = logging.getLogger(__name__)

_GEO_SESSION: requests.Session | None = None


def _get_geo_session() -> requests.Session:
    global _GEO_SESSION
    if _GEO_SESSION is None:
        session = requests.Session()
        retry = Retry(
            total=2,
            backoff_factor=0.3,
            status_forcelist=(429, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
        )
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8, max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _GEO_SESSION = session
    return _GEO_SESSION

_COORD_STRING_RE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*$"
)
_CITY_STATE_RE = re.compile(
    r"^\s*([A-Za-z0-9 .'-]+?)\s*,\s*([A-Za-z ]+?)(?:\s*,\s*(?:US|USA|United States))?\s*$",
    re.IGNORECASE,
)

# Bounding boxes covering contiguous USA (with Canadian border exclusions), Alaska, and Hawaii
_US_REGIONS = (
    # Contiguous 48 states + DC (western & plains up to 49th parallel; eastern Great Lakes / New England)
    (24.3, 49.05, -125.0, -96.0),
    (24.3, 49.4, -96.0, -66.8),
    # Alaska
    (51.0, 71.6, -179.9, -129.9),
    # Hawaii
    (18.8, 22.4, -160.6, -154.7),
)


@dataclass(frozen=True, slots=True)
class LocationPoint:
    label: str
    latitude: float
    longitude: float
    source: str
    country: str = "US"


def is_in_us_bounds(lat: float, lng: float) -> bool:
    """Verify whether a coordinate falls within US geographic bounds."""
    in_region = any(
        min_lat <= lat <= max_lat and min_lng <= lng <= max_lng
        for min_lat, max_lat, min_lng, max_lng in _US_REGIONS
    )
    if not in_region:
        return False
    # Exclude Southern Ontario peninsula / Toronto / Ottawa / Montreal pockets inside coarse box
    if 43.3 <= lat <= 47.0 and -82.0 <= lng <= -77.5:
        return False
    return not (45.1 <= lat <= 49.4 and -79.5 <= lng <= -71.5)


def _resolve_state_code(raw_state: str) -> str | None:
    cleaned = normalize_text(raw_state).upper()
    if cleaned in US_STATE_NAMES:
        return cleaned
    return US_STATE_NAME_TO_CODE.get(cleaned)


def resolve_us_location(raw_input: str | dict) -> tuple[LocationPoint, int]:
    """
    Resolve a location input into a validated US `LocationPoint`.
    Returns `(LocationPoint, external_api_calls_used)`.
    """
    if isinstance(raw_input, dict):
        return _resolve_from_dict(raw_input), 0

    if not isinstance(raw_input, str) or not raw_input.strip():
        raise LocationResolutionError("Location must be a non-empty string or {lat, lng} object.")

    text = normalize_text(raw_input)

    # 1. Check direct "lat, lng" string
    coord_match = _COORD_STRING_RE.match(text)
    if coord_match:
        lat = float(coord_match.group(1))
        lng = float(coord_match.group(2))
        return _validate_coords_point(text, lat, lng, source="coordinates"), 0

    # 2. Check Django cache
    cache_key = "geocode:" + hashlib.sha256(text.lower().encode("utf-8")).hexdigest()[:24]
    cached = cache.get(cache_key)
    if cached is not None:
        return LocationPoint(**cached), 0

    # 3. Local USPlace index lookup ("Austin, TX", "Chicago, Illinois", or major city name)
    local_point = _lookup_local_us_place(text)
    if local_point is not None:
        cache.set(cache_key, asdict(local_point))
        return local_point, 0

    # 4. External free geocoder fallback (1 HTTP call max, US-restricted)
    point = _geocode_external_us(text)
    cache.set(cache_key, asdict(point))
    return point, 1


def _resolve_from_dict(payload: dict) -> LocationPoint:
    try:
        lat = float(payload["lat"])
        lng = float(payload["lng"])
    except (KeyError, TypeError, ValueError) as exc:
        raise LocationResolutionError(
            "Coordinate object must contain numeric 'lat' and 'lng' fields."
        ) from exc
    label = normalize_text(str(payload.get("label") or f"{lat:.4f}, {lng:.4f}"))
    return _validate_coords_point(label, lat, lng, source="coordinates")


def _validate_coords_point(label: str, lat: float, lng: float, source: str) -> LocationPoint:
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise LocationResolutionError(
            f"Coordinates ({lat}, {lng}) are out of valid latitude/longitude bounds."
        )
    if not is_in_us_bounds(lat, lng):
        raise NonUSLocationError(
            f"Location '{label}' ({lat:.4f}, {lng:.4f}) is outside the United States."
        )
    return LocationPoint(label=label, latitude=lat, longitude=lng, source=source)


def _lookup_local_us_place(text: str) -> LocationPoint | None:
    match = _CITY_STATE_RE.match(text)
    if match:
        raw_city = match.group(1)
        raw_state = normalize_text(match.group(2)).upper()
        if raw_state in CA_PROVINCES or raw_state in {"UK", "UNITED KINGDOM", "CANADA", "MEXICO", "MX"}:
            raise NonUSLocationError(
                f"Location '{text}' appears to be outside the United States."
            )
        state_code = _resolve_state_code(raw_state)
        if state_code:
            variants = city_key_variants(raw_city)
            place = (
                USPlace.objects.filter(name_normalized__in=variants, state=state_code)
                .order_by("-population")
                .first()
            )
            if place:
                return LocationPoint(
                    label=f"{place.name}, {place.state}",
                    latitude=place.latitude,
                    longitude=place.longitude,
                    source="local_us_places",
                )
        return None

    # Allow bare major city names like "Chicago" or "Dallas" by picking highest-population match
    if "," not in text:
        variants = city_key_variants(text)
        place = (
            USPlace.objects.filter(name_normalized__in=variants, population__gte=50000)
            .order_by("-population")
            .first()
        )
        if place:
            return LocationPoint(
                label=f"{place.name}, {place.state}",
                latitude=place.latitude,
                longitude=place.longitude,
                source="local_us_places",
            )
    return None


def _geocode_external_us(query: str) -> LocationPoint:
    """Resolve an arbitrary address via Nominatim (US countrycodes=us), fallback Photon on error."""
    headers = {"User-Agent": settings.FUEL_ROUTER["GEOCODER_USER_AGENT"]}
    timeout = min(float(settings.FUEL_ROUTER["REQUEST_TIMEOUT_SECONDS"]), 5.0)
    nominatim_failed = False

    # Try Nominatim with strict countrycodes=us first
    try:
        resp = _get_geo_session().get(
            settings.FUEL_ROUTER["NOMINATIM_BASE_URL"],
            params={"q": query, "format": "jsonv2", "limit": 1, "countrycodes": "us"},
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code == 200:
            items = resp.json()
            if items:
                item = items[0]
                lat = float(item["lat"])
                lng = float(item["lon"])
                if not is_in_us_bounds(lat, lng):
                    raise NonUSLocationError(
                        f"Resolved location '{query}' is outside the United States."
                    )
                return LocationPoint(
                    label=item.get("display_name", query),
                    latitude=lat,
                    longitude=lng,
                    source="nominatim",
                )
        else:
            nominatim_failed = True
    except NonUSLocationError:
        raise
    except requests.RequestException as exc:
        nominatim_failed = True
        logger.warning("Nominatim geocoding failed for '%s': %s", query, exc)

    # Fallback to Photon only if Nominatim errored/rate-limited
    if nominatim_failed:
        try:
            resp = _get_geo_session().get(
                settings.FUEL_ROUTER["GEOCODER_BASE_URL"],
                params={"q": f"{query}, USA", "limit": 3},
                headers=headers,
                timeout=timeout,
            )
            if resp.status_code == 200:
                for feat in resp.json().get("features", []):
                    props = feat.get("properties", {})
                    cc = str(props.get("countrycode", "")).upper()
                    if cc and cc != "US":
                        continue
                    coords = feat.get("geometry", {}).get("coordinates")
                    if coords and len(coords) >= 2:
                        lng, lat = float(coords[0]), float(coords[1])
                        if is_in_us_bounds(lat, lng):
                            name = props.get("name") or query
                            state = props.get("state") or ""
                            label = f"{name}, {state}".strip(", ")
                            return LocationPoint(
                                label=label,
                                latitude=lat,
                                longitude=lng,
                                source="photon",
                            )
        except requests.RequestException as exc:
            logger.warning("Photon geocoding failed for '%s': %s", query, exc)

    raise LocationResolutionError(
        f"Could not resolve '{query}' to a valid location within the United States."
    )
