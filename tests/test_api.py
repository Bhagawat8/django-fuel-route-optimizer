from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.urls import reverse
from rest_framework.test import APIClient

from apps.routing.providers import RouteResult
from apps.stations.models import FuelStation, USPlace
from apps.stations.services import invalidate_station_cache


@pytest.fixture(autouse=True)
def _clear_caches():
    cache.clear()
    invalidate_station_cache()
    yield
    cache.clear()
    invalidate_station_cache()


@pytest.mark.django_db
def test_health_and_stations_endpoints():
    FuelStation.objects.create(
        opis_id=7,
        name="WOODSHED OF BIG CABIN",
        address="I-44, EXIT 283",
        city="Big Cabin",
        state="OK",
        country="US",
        retail_price="3.0073",
        avg_retail_price="3.0073",
        max_retail_price="3.0073",
        latitude=36.544,
        longitude=-95.222,
        geocode_source="test",
    )
    client = APIClient()

    health = client.get(reverse("health-check"))
    assert health.status_code == 200
    assert health.json()["dataset"]["total_unique_stations"] == 1

    stations = client.get(reverse("station-list"), {"state": "OK"})
    assert stations.status_code == 200
    assert stations.json()["count"] == 1


@pytest.mark.django_db
def test_route_optimize_endpoint_with_mocked_routing():
    USPlace.objects.create(
        name="Austin",
        name_normalized="AUSTIN",
        state="TX",
        latitude=30.2672,
        longitude=-97.7431,
        population=961855,
    )
    USPlace.objects.create(
        name="Chicago",
        name_normalized="CHICAGO",
        state="IL",
        latitude=41.8781,
        longitude=-87.6298,
        population=2746388,
    )
    # Seed 3 stations along the straight-line corridor between Austin (-97.74, 30.27) and Chicago (-87.63, 41.88)
    FuelStation.objects.create(
        opis_id=10,
        name="Dallas Stop",
        address="I-35",
        city="Dallas",
        state="TX",
        country="US",
        retail_price="3.1000",
        avg_retail_price="3.1000",
        max_retail_price="3.1000",
        latitude=33.5,
        longitude=-94.9,
        geocode_source="test",
    )
    FuelStation.objects.create(
        opis_id=20,
        name="Missouri Cheap Stop",
        address="I-44",
        city="Springfield",
        state="MO",
        country="US",
        retail_price="2.7500",
        avg_retail_price="2.7500",
        max_retail_price="2.7500",
        latitude=36.9,
        longitude=-91.9,
        geocode_source="test",
    )
    FuelStation.objects.create(
        opis_id=30,
        name="Illinois Stop",
        address="I-55",
        city="Bloomington",
        state="IL",
        country="US",
        retail_price="3.4500",
        avg_retail_price="3.4500",
        max_retail_price="3.4500",
        latitude=39.8,
        longitude=-89.4,
        geocode_source="test",
    )

    mock_route = RouteResult(
        distance_miles=1120.0,
        duration_minutes=980.0,
        coordinates_lng_lat=[
            (-97.7431, 30.2672),
            (-94.9, 33.5),
            (-91.9, 36.9),
            (-89.4, 39.8),
            (-87.6298, 41.8781),
        ],
        provider_name="osrm",
        cache_hit=False,
        external_calls=1,
    )

    client = APIClient()
    with patch("apps.api.services.get_cached_route", return_value=mock_route):
        resp = client.post(
            reverse("route-optimize"),
            {"start": "Austin, TX", "finish": "Chicago, IL"},
            format="json",
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["route_summary"]["total_distance_miles"] == 1120.0
    assert body["route_summary"]["total_fuel_stops"] >= 1
    assert body["meta"]["external_api_calls"] == 1
    assert body["map_geojson"]["type"] == "FeatureCollection"
    assert len(body["map_geojson"]["features"]) >= 4

    # Verify interactive HTML preview works
    preview_resp = client.get(reverse("route-preview", kwargs={"route_id": body["route_id"]}))
    assert preview_resp.status_code == 200
    assert b"leaflet" in preview_resp.content.lower()

    # Second identical call hits final-plan cache with 0 external API calls
    with patch("apps.api.services.get_cached_route") as mock_route_fn:
        cached_resp = client.post(
            reverse("route-optimize"),
            {"start": "Austin, TX", "finish": "Chicago, IL"},
            format="json",
        )
    assert cached_resp.status_code == 200
    mock_route_fn.assert_not_called()
    cached_body = cached_resp.json()
    assert cached_body["meta"]["route_cache_hit"] is True
    assert cached_body["meta"]["external_api_calls"] == 0
    assert cached_body["route_summary"] == body["route_summary"]


@pytest.mark.django_db
def test_missing_start_or_finish_returns_400():
    client = APIClient()

    empty_post = client.post(reverse("route-optimize"), {}, format="json")
    assert empty_post.status_code == 400
    assert empty_post.json()["error"]["code"] == "validation_error"

    empty_get = client.get(reverse("route-optimize"))
    assert empty_get.status_code == 400

    partial_post = client.post(reverse("route-optimize"), {"start": "Austin, TX"}, format="json")
    assert partial_post.status_code == 400


@pytest.mark.django_db
def test_get_route_optimize_and_sparse_corridor_auto_widening():
    USPlace.objects.create(
        name="El Paso",
        name_normalized="EL PASO",
        state="TX",
        latitude=31.7619,
        longitude=-106.485,
        population=678815,
    )
    USPlace.objects.create(
        name="Tucson",
        name_normalized="TUCSON",
        state="AZ",
        latitude=32.2226,
        longitude=-110.9747,
        population=542629,
    )
    # Place a single station ~22 miles north of the straight I-10 line (outside default 15 mi radius)
    FuelStation.objects.create(
        opis_id=501,
        name="Desert Oasis Stop",
        address="US-70",
        city="Safford",
        state="AZ",
        country="US",
        retail_price="3.2500",
        avg_retail_price="3.2500",
        max_retail_price="3.2500",
        latitude=32.32,
        longitude=-108.7,
        geocode_source="test",
    )

    mock_route = RouteResult(
        distance_miles=580.0,
        duration_minutes=500.0,
        coordinates_lng_lat=[(-106.485, 31.7619), (-108.7, 32.0), (-110.9747, 32.2226)],
        provider_name="osrm",
        cache_hit=False,
        external_calls=1,
    )

    client = APIClient()
    with patch("apps.api.services.get_cached_route", return_value=mock_route):
        resp = client.get(
            reverse("route-optimize"),
            {"start": "El Paso, TX", "finish": "Tucson, AZ"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["corridor_radius_miles_used"] == 30.0
    assert body["route_summary"]["total_fuel_stops"] == 1


@pytest.mark.django_db
def test_unreachable_route_returns_422_when_no_stations_exist():
    USPlace.objects.create(
        name="Boise",
        name_normalized="BOISE",
        state="ID",
        latitude=43.615,
        longitude=-116.2023,
        population=235684,
    )
    USPlace.objects.create(
        name="Denver",
        name_normalized="DENVER",
        state="CO",
        latitude=39.7392,
        longitude=-104.9903,
        population=715522,
    )
    mock_route = RouteResult(
        distance_miles=830.0,
        duration_minutes=740.0,
        coordinates_lng_lat=[(-116.2023, 43.615), (-104.9903, 39.7392)],
        provider_name="osrm",
        cache_hit=False,
        external_calls=1,
    )
    client = APIClient()
    with patch("apps.api.services.get_cached_route", return_value=mock_route):
        resp = client.post(
            reverse("route-optimize"),
            {"start": "Boise, ID", "finish": "Denver, CO"},
            format="json",
        )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "unreachable_fuel_route"


@pytest.mark.django_db
def test_non_us_coordinates_return_400_non_us_location():
    client = APIClient()
    resp = client.post(
        reverse("route-optimize"),
        {
            "start": {"lat": 51.5074, "lng": -0.1278},
            "finish": {"lat": 30.2672, "lng": -97.7431},
        },
        format="json",
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "non_us_location"


@pytest.mark.django_db
def test_invalid_vehicle_tuning_params_return_400():
    client = APIClient()
    resp = client.post(
        reverse("route-optimize"),
        {"start": "Austin, TX", "finish": "Chicago, IL", "max_range_miles": -100, "mpg": 0},
        format="json",
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "validation_error"


@pytest.mark.django_db
def test_route_preview_unknown_id_returns_404():
    client = APIClient()
    resp = client.get("/api/v1/routes/preview/nonexistentid1234/")
    assert resp.status_code == 404
