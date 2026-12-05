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

    # Filter to stations strictly between 0 and total_distance_miles; keep cheapest at identical mileposts
    in_bounds = [
        s for s in corridor_stations if 0.0 < s.milepost_miles < total_distance_miles
    ]
    deduped = _dedupe_same_milepost(in_bounds)

    corridor_avg_price = (
        sum(s.retail_price for s in deduped) / len(deduped)
        if deduped
        else _fallback_national_avg(corridor_stations)
    )

    # Short-circuit: destination directly reachable on starting tank
    if total_distance_miles <= start_fuel_miles + 1e-6:
        starting_gal_used = total_gallons_consumed
        total_cost = starting_gal_used * corridor_avg_price
        return OptimizationResult(
            total_distance_miles=round(total_distance_miles, 2),
            vehicle_max_range_miles=max_range_miles,
            vehicle_mpg=mpg,
            initial_fuel_miles=start_fuel_miles,
            fuel_stops=[],
            gallons_purchased_on_route=0.0,
            on_route_fuel_cost_usd=0.0,
            total_gallons_consumed=round(total_gallons_consumed, 3),
            starting_tank_gallons_used=round(starting_gal_used, 3),
            starting_tank_cost_usd=round(total_cost, 2),
            total_fuel_cost_usd=round(total_cost, 2),
            weighted_avg_price_per_gallon=round(corridor_avg_price, 4),
            corridor_avg_price_per_gallon=round(corridor_avg_price, 4),
            estimated_savings_usd=0.0,
        )

    if not deduped:
        raise UnreachableRouteError(
            "No fuel stations were found along this route corridor.",
            details={"total_distance_miles": round(total_distance_miles, 2)},
        )

    # Pick optimal starting station reachable from mile 0 with `start_fuel_miles`
    first_reachable = [s for s in deduped if s.milepost_miles <= start_fuel_miles + 1e-6]
    if not first_reachable:
        raise UnreachableRouteError(
            f"No fuel station is reachable within initial range ({start_fuel_miles:.0f} miles) of start.",
            details={
                "first_station_milepost": deduped[0].milepost_miles,
                "initial_fuel_miles": start_fuel_miles,
            },
        )

    # Start at the first reachable station; lookahead naturally skips suboptimal early stops (buys 0)
    idx = 0
    curr_pos = deduped[0].milepost_miles
    curr_fuel = start_fuel_miles - curr_pos
    planned_stops: list[PlannedFuelStop] = []

    while True:
        curr_station = deduped[idx]
        dist_to_finish = total_distance_miles - curr_pos

        # Look for stations strictly ahead within max_range_miles
        reachable_ahead: list[int] = []
        for j in range(idx + 1, len(deduped)):
            if deduped[j].milepost_miles - curr_pos <= max_range_miles + 1e-6:
                reachable_ahead.append(j)
            else:
                break

        # Find the first strictly cheaper station ahead within range
        cheaper_idx: int | None = None
        for j in reachable_ahead:
            if deduped[j].retail_price < curr_station.retail_price:
                cheaper_idx = j
                break

        if cheaper_idx is not None:
            next_station = deduped[cheaper_idx]
            needed_miles = next_station.milepost_miles - curr_pos
            buy_miles = max(0.0, needed_miles - curr_fuel)
            fuel_after = curr_fuel + buy_miles
            if buy_miles > 1e-6:
                gallons = buy_miles / mpg
                planned_stops.append(
                    PlannedFuelStop(
                        stop_number=len(planned_stops) + 1,
                        station=curr_station,
                        gallons_purchased=round(gallons, 3),
                        cost_usd=round(gallons * curr_station.retail_price, 2),
                        fuel_on_arrival_miles=round(curr_fuel, 2),
                        fuel_after_fill_miles=round(fuel_after, 2),
                    )
                )
            idx = cheaper_idx
            curr_pos = next_station.milepost_miles
            curr_fuel = max(0.0, fuel_after - needed_miles)
            continue

        # No strictly cheaper station within max_range_miles:
        # If destination is reachable from here, buy only enough to finish!
        if dist_to_finish <= max_range_miles + 1e-6:
            buy_miles = max(0.0, dist_to_finish - curr_fuel)
            fuel_after = curr_fuel + buy_miles
            if buy_miles > 1e-6:
                gallons = buy_miles / mpg
                planned_stops.append(
                    PlannedFuelStop(
                        stop_number=len(planned_stops) + 1,
                        station=curr_station,
                        gallons_purchased=round(gallons, 3),
                        cost_usd=round(gallons * curr_station.retail_price, 2),
                        fuel_on_arrival_miles=round(curr_fuel, 2),
                        fuel_after_fill_miles=round(fuel_after, 2),
                    )
                )
            break

        # Destination not yet in range and no cheaper station ahead: must have a reachable station
        if not reachable_ahead:
            raise UnreachableRouteError(
                f"Route gap exceeds {max_range_miles:.0f}-mile maximum range after mile {curr_pos:.1f}.",
                details={
                    "stuck_at_milepost": round(curr_pos, 2),
                    "remaining_miles": round(dist_to_finish, 2),
                    "max_range_miles": max_range_miles,
                },
            )

        # Fill tank to max_range_miles and move to the cheapest reachable station ahead
        buy_miles = max(0.0, max_range_miles - curr_fuel)
        fuel_after = curr_fuel + buy_miles
        if buy_miles > 1e-6:
            gallons = buy_miles / mpg
            planned_stops.append(
                PlannedFuelStop(
                    stop_number=len(planned_stops) + 1,
                    station=curr_station,
                    gallons_purchased=round(gallons, 3),
                    cost_usd=round(gallons * curr_station.retail_price, 2),
                    fuel_on_arrival_miles=round(curr_fuel, 2),
                    fuel_after_fill_miles=round(fuel_after, 2),
                )
            )

        next_idx = min(
            reachable_ahead,
            key=lambda j: (deduped[j].retail_price, -deduped[j].milepost_miles),
        )
        next_station = deduped[next_idx]
        travel = next_station.milepost_miles - curr_pos
        idx = next_idx
        curr_pos = next_station.milepost_miles
        curr_fuel = max(0.0, fuel_after - travel)

    gallons_on_route = sum(s.gallons_purchased for s in planned_stops)
    on_route_cost = sum(s.cost_usd for s in planned_stops)

    # Price starting tank fuel using origin-region stations (first 150 mi) when available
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
