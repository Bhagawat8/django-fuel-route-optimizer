import pytest

from apps.api.exceptions import UnreachableRouteError
from apps.optimizer.engine import optimize_fuel_stops
from apps.routing.geometry import CorridorStation


def _station(opis_id: int, mile: float, price: float, state: str = "TX") -> CorridorStation:
    return CorridorStation(
        opis_id=opis_id,
        name=f"Station {opis_id}",
        address="I-10 Exit 1",
        city="TestCity",
        state=state,
        country="US",
        retail_price=price,
        avg_retail_price=price,
        quote_count=1,
        latitude=30.0,
        longitude=-97.0,
        geocode_source="test",
        milepost_miles=mile,
        distance_from_route_miles=1.0,
    )


def test_short_route_within_500_miles_requires_zero_stops():
    stations = [_station(1, 150.0, 3.00), _station(2, 300.0, 2.80)]
    res = optimize_fuel_stops(350.0, stations, max_range_miles=500.0, mpg=10.0)

    assert res.fuel_stops == []
    assert res.total_gallons_consumed == 35.0
    assert res.on_route_fuel_cost_usd == 0.0
    assert res.total_fuel_cost_usd == pytest.approx(35.0 * 2.90, abs=0.05)


def test_long_route_picks_cheapest_stations_with_variable_fill():
    # Total 1200 mi, max range 500 mi, 10 MPG (50 gal tank).
    # Stations:
    #   S1 at 200 mi ($4.00) - expensive, skip or buy minimal
    #   S2 at 400 mi ($3.50) - reachable from 0; next cheaper is S3 at 750 ($2.50), dist=350 <= 500!
    #   S3 at 750 mi ($2.50) - cheapest! Fill only enough to reach 1200 (450 mi = 45 gal)!
    #   S4 at 950 mi ($3.80) - should be skipped because S3 -> Finish (450 mi) <= 500 mi!
    stations = [
        _station(1, 200.0, 4.00),
        _station(2, 400.0, 3.50),
        _station(3, 750.0, 2.50),
        _station(4, 950.0, 3.80),
    ]
    res = optimize_fuel_stops(1200.0, stations, max_range_miles=500.0, mpg=10.0)

    # From start (500 mi fuel), arrives at S1(200) with 300 left -> sees S2(400) cheaper, needs 200, buys 0.
    # Arrives at S2(400) with 100 left -> sees S3(750) cheaper, needs 350, buys 250 mi (25 gal @ $3.50 = $87.50).
    # Arrives at S3(750) with 0 left -> finish(1200) is 450 mi away, buys 450 mi (45 gal @ $2.50 = $112.50).
    assert [s.station.opis_id for s in res.fuel_stops] == [2, 3]
    assert res.fuel_stops[0].gallons_purchased == pytest.approx(25.0, abs=0.01)
    assert res.fuel_stops[1].gallons_purchased == pytest.approx(45.0, abs=0.01)
    assert res.on_route_fuel_cost_usd == pytest.approx(200.0, abs=0.05)
    assert res.total_gallons_consumed == pytest.approx(120.0, abs=0.01)


def test_route_fills_full_when_current_station_is_cheapest_in_window():
    # S1 at 400 mi ($2.50) is cheapest in [400, 900]; S2 at 850 mi ($3.20); finish at 1100 mi.
    stations = [
        _station(1, 400.0, 2.50),
        _station(2, 850.0, 3.20),
    ]
    res = optimize_fuel_stops(1100.0, stations, max_range_miles=500.0, mpg=10.0)

    # At S1(400): arrives with 100 mi -> fills full to 500 mi (+40 gal @ $2.50 = $100)
    # Drives 450 mi to S2(850), arrives with 50 mi left -> finish is 250 mi -> buys 200 mi (+20 gal @ $3.20 = $64)
    assert [s.station.opis_id for s in res.fuel_stops] == [1, 2]
    assert res.fuel_stops[0].gallons_purchased == pytest.approx(40.0, abs=0.01)
    assert res.fuel_stops[1].gallons_purchased == pytest.approx(20.0, abs=0.01)
    assert res.on_route_fuel_cost_usd == pytest.approx(164.0, abs=0.05)


def test_unreachable_gap_raises_error():
    stations = [_station(1, 200.0, 3.00), _station(2, 800.0, 3.00)]
    with pytest.raises(UnreachableRouteError):
        optimize_fuel_stops(1000.0, stations, max_range_miles=500.0, mpg=10.0)


def test_same_milepost_stations_pick_cheapest():
    stations = [
        _station(1, 450.0, 3.99),
        _station(2, 450.0, 2.89),
    ]
    res = optimize_fuel_stops(700.0, stations, max_range_miles=500.0, mpg=10.0)
    assert len(res.fuel_stops) == 1
    assert res.fuel_stops[0].station.opis_id == 2


def test_origin_tank_pricing_and_detour_miles_reporting():
    # Origin station at mile 50 ($4.00) sets starting tank price (~$4.00/gal = $200 for 50 gal),
    # while stop #1 at mile 400 ($2.50) buys 20 gal ($50) and is 1.0 mi off-route (2.0 mi detour).
    stations = [
        _station(1, 50.0, 4.00),
        _station(2, 400.0, 2.50),
    ]
    res = optimize_fuel_stops(700.0, stations, max_range_miles=500.0, mpg=10.0)
    assert [s.station.opis_id for s in res.fuel_stops] == [2]
    assert res.starting_tank_cost_usd == pytest.approx(200.0, abs=0.05)
    assert res.on_route_fuel_cost_usd == pytest.approx(50.0, abs=0.05)
    assert res.total_fuel_cost_usd == pytest.approx(250.0, abs=0.05)
    assert res.estimated_detour_miles == pytest.approx(2.0, abs=0.01)
