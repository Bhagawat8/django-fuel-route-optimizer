"""Mathematically optimal fixed-route fuel stop optimizer (500-mile range, 10 MPG)."""

from __future__ import annotations

from dataclasses import dataclass

from apps.api.exceptions import UnreachableRouteError
from apps.routing.geometry import CorridorStation


@dataclass(frozen=True, slots=True)
class PlannedFuelStop:
    stop_number: int
    station: CorridorStation
    gallons_purchased: float
    cost_usd: float
    fuel_on_arrival_miles: float
    fuel_after_fill_miles: float


@dataclass(frozen=True, slots=True)
class OptimizationResult:
    total_distance_miles: float
    vehicle_max_range_miles: float
    vehicle_mpg: float
    initial_fuel_miles: float
    fuel_stops: list[PlannedFuelStop]
    gallons_purchased_on_route: float
    on_route_fuel_cost_usd: float
    total_gallons_consumed: float
    starting_tank_gallons_used: float
    starting_tank_cost_usd: float
    total_fuel_cost_usd: float
    weighted_avg_price_per_gallon: float
    corridor_avg_price_per_gallon: float
    estimated_savings_usd: float
    estimated_detour_miles: float = 0.0


def _record_stop_if_needed(
    planned_stops: list[PlannedFuelStop],
    station: CorridorStation,
    buy_miles: float,
    curr_fuel: float,
    mpg: float,
) -> float:
    """Append a planned fuel stop when `buy_miles > 0` and return post-fill range in miles."""
    fuel_after = curr_fuel + buy_miles
    if buy_miles > 1e-6:
        gallons = buy_miles / mpg
        planned_stops.append(
            PlannedFuelStop(
                stop_number=len(planned_stops) + 1,
                station=station,
                gallons_purchased=round(gallons, 3),
                cost_usd=round(gallons * station.retail_price, 2),
                fuel_on_arrival_miles=round(curr_fuel, 2),
                fuel_after_fill_miles=round(fuel_after, 2),
            )
        )
    return fuel_after


def _build_short_trip_result(
    total_distance_miles: float,
    max_range_miles: float,
    mpg: float,
    start_fuel_miles: float,
    total_gallons_consumed: float,
    corridor_avg_price: float,
) -> OptimizationResult:
    """Return a zero-stop plan when the starting tank already reaches the destination."""
    total_cost = total_gallons_consumed * corridor_avg_price
    return OptimizationResult(
        total_distance_miles=round(total_distance_miles, 2),
        vehicle_max_range_miles=max_range_miles,
        vehicle_mpg=mpg,
        initial_fuel_miles=start_fuel_miles,
        fuel_stops=[],
        gallons_purchased_on_route=0.0,
        on_route_fuel_cost_usd=0.0,
        total_gallons_consumed=round(total_gallons_consumed, 3),
        starting_tank_gallons_used=round(total_gallons_consumed, 3),
        starting_tank_cost_usd=round(total_cost, 2),
        total_fuel_cost_usd=round(total_cost, 2),
        weighted_avg_price_per_gallon=round(corridor_avg_price, 4),
        corridor_avg_price_per_gallon=round(corridor_avg_price, 4),
        estimated_savings_usd=0.0,
    )


def _select_next_stop_plan(
    deduped: list[CorridorStation],
    idx: int,
    curr_pos: float,
    curr_fuel: float,
    total_distance_miles: float,
    max_range_miles: float,
    mpg: float,
    planned_stops: list[PlannedFuelStop],
) -> tuple[int, float, float] | None:
    """Execute one lookahead decision step; returns next `(idx, pos, fuel)` or `None` at finish."""
    curr_station = deduped[idx]
    dist_to_finish = total_distance_miles - curr_pos

    reachable_ahead: list[int] = []
    for j in range(idx + 1, len(deduped)):
        if deduped[j].milepost_miles - curr_pos <= max_range_miles + 1e-6:
            reachable_ahead.append(j)
        else:
            break

    cheaper_idx = next(
        (j for j in reachable_ahead if deduped[j].retail_price < curr_station.retail_price),
        None,
    )
    if cheaper_idx is not None:
        next_station = deduped[cheaper_idx]
        needed_miles = next_station.milepost_miles - curr_pos
        buy_miles = max(0.0, needed_miles - curr_fuel)
        fuel_after = _record_stop_if_needed(planned_stops, curr_station, buy_miles, curr_fuel, mpg)
        return cheaper_idx, next_station.milepost_miles, max(0.0, fuel_after - needed_miles)

    if dist_to_finish <= max_range_miles + 1e-6:
        buy_miles = max(0.0, dist_to_finish - curr_fuel)
        _record_stop_if_needed(planned_stops, curr_station, buy_miles, curr_fuel, mpg)
        return None

    if not reachable_ahead:
        raise UnreachableRouteError(
            f"Route gap exceeds {max_range_miles:.0f}-mile maximum range after mile {curr_pos:.1f}.",
            details={
                "stuck_at_milepost": round(curr_pos, 2),
                "remaining_miles": round(dist_to_finish, 2),
                "max_range_miles": max_range_miles,
            },
        )

    buy_miles = max(0.0, max_range_miles - curr_fuel)
    fuel_after = _record_stop_if_needed(planned_stops, curr_station, buy_miles, curr_fuel, mpg)
    next_idx = min(
        reachable_ahead,
        key=lambda j: (deduped[j].retail_price, -deduped[j].milepost_miles),
    )
    next_station = deduped[next_idx]
    travel = next_station.milepost_miles - curr_pos
    return next_idx, next_station.milepost_miles, max(0.0, fuel_after - travel)


def _summarize_optimization(
    *,
    total_distance_miles: float,
    max_range_miles: float,
    mpg: float,
    start_fuel_miles: float,
    total_gallons_consumed: float,
    corridor_avg_price: float,
    deduped: list[CorridorStation],
    planned_stops: list[PlannedFuelStop],
) -> OptimizationResult:
    """Aggregate planned stops, origin-tank pricing, savings, and detour estimates."""
    gallons_on_route = sum(s.gallons_purchased for s in planned_stops)
    on_route_cost = sum(s.cost_usd for s in planned_stops)

    origin_stations = [s for s in deduped if s.milepost_miles <= 150.0]
    starting_gal_used = max(0.0, total_gallons_consumed - gallons_on_route)
    starting_price_ref = (
        sum(s.retail_price for s in origin_stations) / len(origin_stations)
        if origin_stations
        else (planned_stops[0].station.retail_price if planned_stops else corridor_avg_price)
    )
    starting_cost = starting_gal_used * starting_price_ref
    total_cost = on_route_cost + starting_cost
    weighted_avg = total_cost / total_gallons_consumed if total_gallons_consumed > 0 else 0.0
    baseline_cost = total_gallons_consumed * corridor_avg_price
    savings = max(0.0, baseline_cost - total_cost)
    detour_miles = sum(2.0 * s.station.distance_from_route_miles for s in planned_stops)

    return OptimizationResult(
        total_distance_miles=round(total_distance_miles, 2),
        vehicle_max_range_miles=max_range_miles,
        vehicle_mpg=mpg,
        initial_fuel_miles=start_fuel_miles,
        fuel_stops=planned_stops,
        gallons_purchased_on_route=round(gallons_on_route, 3),
        on_route_fuel_cost_usd=round(on_route_cost, 2),
        total_gallons_consumed=round(total_gallons_consumed, 3),
        starting_tank_gallons_used=round(starting_gal_used, 3),
        starting_tank_cost_usd=round(starting_cost, 2),
        total_fuel_cost_usd=round(total_cost, 2),
        weighted_avg_price_per_gallon=round(weighted_avg, 4),
        corridor_avg_price_per_gallon=round(corridor_avg_price, 4),
        estimated_savings_usd=round(savings, 2),
        estimated_detour_miles=round(detour_miles, 2),
    )


def optimize_fuel_stops(
    total_distance_miles: float,
    corridor_stations: list[CorridorStation],
    *,
    max_range_miles: float = 500.0,
    mpg: float = 10.0,
    initial_fuel_miles: float | None = None,
) -> OptimizationResult:
    """
    Compute the minimum-cost sequence of fuel stops and exact fuel quantities along a route.

    Uses the optimal variable-fill lookahead algorithm:
      - At any station `i`, if a strictly cheaper station `j` exists within `max_range_miles`
        ahead, purchase only enough fuel to reach `j` (0 if already carrying enough).
      - Otherwise, if the destination is within `max_range_miles`, purchase only enough fuel
        to reach the destination; else fill the tank to `max_range_miles` and proceed to the
        cheapest reachable station ahead.
    """
    if max_range_miles <= 0 or mpg <= 0:
        raise ValueError("max_range_miles and mpg must be positive.")

    start_fuel_miles = max_range_miles if initial_fuel_miles is None else initial_fuel_miles
    start_fuel_miles = max(0.0, min(start_fuel_miles, max_range_miles))
    total_gallons_consumed = total_distance_miles / mpg

    in_bounds = [s for s in corridor_stations if 0.0 < s.milepost_miles < total_distance_miles]
    deduped = _dedupe_same_milepost(in_bounds)
    corridor_avg_price = (
        sum(s.retail_price for s in deduped) / len(deduped)
        if deduped
        else _fallback_national_avg(corridor_stations)
    )

    if total_distance_miles <= start_fuel_miles + 1e-6:
        return _build_short_trip_result(
            total_distance_miles,
            max_range_miles,
            mpg,
            start_fuel_miles,
            total_gallons_consumed,
            corridor_avg_price,
        )

    if not deduped:
        raise UnreachableRouteError(
            "No fuel stations were found along this route corridor.",
            details={"total_distance_miles": round(total_distance_miles, 2)},
        )

    if not any(s.milepost_miles <= start_fuel_miles + 1e-6 for s in deduped):
        raise UnreachableRouteError(
            f"No fuel station is reachable within initial range ({start_fuel_miles:.0f} miles) of start.",
            details={
                "first_station_milepost": deduped[0].milepost_miles,
                "initial_fuel_miles": start_fuel_miles,
            },
        )

    idx = 0
    curr_pos = deduped[0].milepost_miles
    curr_fuel = start_fuel_miles - curr_pos
    planned_stops: list[PlannedFuelStop] = []
    while True:
        step = _select_next_stop_plan(
            deduped, idx, curr_pos, curr_fuel, total_distance_miles, max_range_miles, mpg, planned_stops
        )
        if step is None:
            break
        idx, curr_pos, curr_fuel = step

    return _summarize_optimization(
        total_distance_miles=total_distance_miles,
        max_range_miles=max_range_miles,
        mpg=mpg,
        start_fuel_miles=start_fuel_miles,
        total_gallons_consumed=total_gallons_consumed,
        corridor_avg_price=corridor_avg_price,
        deduped=deduped,
        planned_stops=planned_stops,
    )


def _dedupe_same_milepost(stations: list[CorridorStation]) -> list[CorridorStation]:
    """Keep the cheapest station when multiple stations share virtually identical mileposts."""
    if not stations:
        return []
    ordered = sorted(stations, key=lambda s: (round(s.milepost_miles, 2), s.retail_price))
    result: list[CorridorStation] = [ordered[0]]
    for s in ordered[1:]:
        if abs(s.milepost_miles - result[-1].milepost_miles) < 0.01:
            if s.retail_price < result[-1].retail_price:
                result[-1] = s
        else:
            result.append(s)
    return result


def _fallback_national_avg(stations: list[CorridorStation]) -> float:
    if stations:
        return sum(s.retail_price for s in stations) / len(stations)
    return 3.40
