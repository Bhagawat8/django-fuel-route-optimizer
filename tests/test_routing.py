from unittest.mock import MagicMock, patch

import numpy as np
import polyline as polyline_codec
import pytest

from apps.api.exceptions import NonUSLocationError
from apps.routing.geocoder import LocationPoint, is_in_us_bounds, resolve_us_location
from apps.routing.geometry import (
    compute_cumulative_miles,
    project_stations_onto_route,
    simplify_polyline,
)
from apps.routing.providers import OpenRouteServiceProvider, OSRMProvider
from apps.stations.models import USPlace
from apps.stations.services import StationArrays


@pytest.mark.django_db
def test_resolve_local_us_place_uses_zero_external_calls():
    USPlace.objects.create(
        name="Austin",
        name_normalized="AUSTIN",
        state="TX",
        latitude=30.2672,
        longitude=-97.7431,
        population=961855,
    )
    point, calls = resolve_us_location("Austin, TX")
    assert calls == 0
    assert point.label == "Austin, TX"
    assert point.latitude == pytest.approx(30.2672)


def test_resolve_coordinate_input_and_reject_non_us():
    point, calls = resolve_us_location({"lat": 41.8781, "lng": -87.6298})
    assert calls == 0
    assert point.source == "coordinates"

    with pytest.raises(NonUSLocationError):
        resolve_us_location({"lat": 51.5074, "lng": -0.1278})  # London, UK

    assert is_in_us_bounds(30.2672, -97.7431) is True  # Austin, TX
    assert is_in_us_bounds(42.8864, -78.8784) is True  # Buffalo, NY
    assert is_in_us_bounds(44.4759, -73.2121) is True  # Burlington, VT
    assert is_in_us_bounds(61.2181, -149.9003) is True  # Anchorage, AK
    assert is_in_us_bounds(21.3069, -157.8583) is True  # Honolulu, HI
    assert is_in_us_bounds(43.6532, -79.3832) is False  # Toronto, ON
    assert is_in_us_bounds(45.5017, -73.5673) is False  # Montreal, QC
    assert is_in_us_bounds(49.2827, -123.1207) is False  # Vancouver, BC
    assert is_in_us_bounds(48.8566, 2.3522) is False  # Paris, France


def test_corridor_projection_ranks_stations_by_milepost():
    # Straight east-west segment along lat 35.0 from lng -100.0 to -90.0 (~565 miles)
    coords = [(-100.0, 35.0), (-95.0, 35.0), (-90.0, 35.0)]
    cum = compute_cumulative_miles(coords)
    assert cum[-1] > 500.0

    stations = StationArrays(
        ids=np.array([1, 2, 3]),
        opis_ids=np.array([101, 102, 103]),
        prices=np.array([3.10, 2.95, 2.50]),
        lats=np.array([35.05, 35.02, 37.50]),  # station 103 is > 170 mi off-route!
        lngs=np.array([-98.0, -93.0, -95.0]),
        metadata=(
            {
                "id": 1,
                "opis_id": 101,
                "name": "Near Start",
                "address": "I-40",
                "city": "Elk City",
                "state": "OK",
                "country": "US",
                "retail_price": 3.10,
                "avg_retail_price": 3.10,
                "quote_count": 1,
                "latitude": 35.05,
                "longitude": -98.0,
                "geocode_source": "test",
            },
            {
                "id": 2,
                "opis_id": 102,
                "name": "Near End",
                "address": "I-40",
                "city": "Conway",
                "state": "AR",
                "country": "US",
                "retail_price": 2.95,
                "avg_retail_price": 2.95,
                "quote_count": 1,
                "latitude": 35.02,
                "longitude": -93.0,
                "geocode_source": "test",
            },
            {
                "id": 3,
                "opis_id": 103,
                "name": "Too Far",
                "address": "Off Route",
                "city": "Wichita",
                "state": "KS",
                "country": "US",
                "retail_price": 2.50,
                "avg_retail_price": 2.50,
                "quote_count": 1,
                "latitude": 37.50,
                "longitude": -95.0,
                "geocode_source": "test",
            },
        ),
    )

    corridor = project_stations_onto_route(coords, cum, stations, max_corridor_miles=15.0)
    assert [s.opis_id for s in corridor] == [101, 102]
    assert corridor[0].milepost_miles < corridor[1].milepost_miles


def test_simplify_polyline_reduces_dense_points_and_keeps_endpoints():
    dense = [(-120.0 + i * 0.001, 35.0 + (i % 3) * 0.0001) for i in range(5000)]
    simplified = simplify_polyline(dense, tolerance_deg=0.0015, max_points=600)
    assert len(simplified) <= 600
    assert simplified[0] == (round(dense[0][0], 5), round(dense[0][1], 5))
    assert simplified[-1] == (round(dense[-1][0], 5), round(dense[-1][1], 5))


def test_osrm_provider_decodes_encoded_polyline_in_lng_lat_order():
    encoded = polyline_codec.encode([(30.2672, -97.7431), (41.8781, -87.6298)])
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "code": "Ok",
        "routes": [{"geometry": encoded, "distance": 160934.4, "duration": 7200.0}],
    }
    mock_resp.raise_for_status.return_value = None

    mock_session = MagicMock()
    mock_session.get.return_value = mock_resp

    with patch("apps.routing.providers._get_http_session", return_value=mock_session):
        res = OSRMProvider().fetch_route(
            LocationPoint("Austin, TX", 30.2672, -97.7431, "test"),
            LocationPoint("Chicago, IL", 41.8781, -87.6298, "test"),
        )

    assert res.distance_miles == 100.0
    assert res.duration_minutes == 120.0
    assert res.coordinates_lng_lat[0] == pytest.approx((-97.7431, 30.2672), abs=1e-4)
    assert res.coordinates_lng_lat[-1] == pytest.approx((-87.6298, 41.8781), abs=1e-4)


def test_openrouteservice_provider_parses_geojson_route(settings):
    settings.FUEL_ROUTER["ORS_API_KEY"] = "test-key"
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "features": [
            {
                "properties": {"summary": {"distance": 321868.8, "duration": 10800.0}},
                "geometry": {"coordinates": [[-97.7431, 30.2672], [-95.3698, 29.7604]]},
            }
        ]
    }
    mock_resp.raise_for_status.return_value = None

    mock_session = MagicMock()
    mock_session.post.return_value = mock_resp

    with patch("apps.routing.providers._get_http_session", return_value=mock_session):
        res = OpenRouteServiceProvider().fetch_route(
            LocationPoint("Austin, TX", 30.2672, -97.7431, "test"),
            LocationPoint("Houston, TX", 29.7604, -95.3698, "test"),
        )

    assert res.provider_name == "openrouteservice"
    assert res.distance_miles == 200.0
    assert res.duration_minutes == 180.0


@pytest.mark.django_db
def test_external_geocoder_falls_back_to_photon_on_nominatim_error():
    nominatim_err = MagicMock()
    nominatim_err.status_code = 503

    photon_ok = MagicMock()
    photon_ok.status_code = 200
    photon_ok.json.return_value = {
        "features": [
            {
                "properties": {"countrycode": "US", "name": "Space Needle", "state": "Washington"},
                "geometry": {"coordinates": [-122.3493, 47.6205]},
            }
        ]
    }

    mock_session = MagicMock()
    mock_session.get.side_effect = [nominatim_err, photon_ok]

    with patch("apps.routing.geocoder._get_geo_session", return_value=mock_session):
        point, calls = resolve_us_location("400 Broad St, Seattle, WA")

    assert calls == 1
    assert point.source == "photon"
    assert point.latitude == pytest.approx(47.6205)


def test_openrouteservice_missing_api_key_raises_provider_error(settings):
    from apps.routing.providers import RoutingProviderError

    settings.FUEL_ROUTER["ORS_API_KEY"] = ""
    with pytest.raises(RoutingProviderError):
        OpenRouteServiceProvider().fetch_route(
            LocationPoint("Austin, TX", 30.2672, -97.7431, "test"),
            LocationPoint("Houston, TX", 29.7604, -95.3698, "test"),
        )


def test_openrouteservice_http_failure_raises_provider_error(settings):
    import requests

    from apps.routing.providers import RoutingProviderError

    settings.FUEL_ROUTER["ORS_API_KEY"] = "test-key"
    mock_session = MagicMock()
    mock_session.post.side_effect = requests.RequestException("service down")
    with (
        patch("apps.routing.providers._get_http_session", return_value=mock_session),
        pytest.raises(RoutingProviderError),
    ):
        OpenRouteServiceProvider().fetch_route(
            LocationPoint("Austin, TX", 30.2672, -97.7431, "test"),
            LocationPoint("Houston, TX", 29.7604, -95.3698, "test"),
        )
