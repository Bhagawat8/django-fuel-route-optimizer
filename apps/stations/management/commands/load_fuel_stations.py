"""Management command to ingest fuel-prices-for-be-assessment.csv and US places."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import geonamescache
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.stations.geocoding_utils import (
    STATE_CENTROIDS,
    city_key_variants,
    country_for_state,
    normalize_city_key,
    normalize_text,
)
from apps.stations.models import FuelPriceQuote, FuelStation, USPlace
from apps.stations.services import invalidate_station_cache


class Command(BaseCommand):
    help = "Load OPIS fuel stations from CSV and populate local US city gazetteer."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--csv",
            type=str,
            default=str(settings.FUEL_ROUTER["FUEL_CSV_PATH"]),
            help="Path to the OPIS fuel prices CSV file.",
        )
        parser.add_argument(
            "--geocode-cache",
            type=str,
            default=str(settings.FUEL_ROUTER["GEOCODE_CACHE_PATH"]),
            help="Path to precomputed city_state_geocodes.json lookup.",
        )

    def handle(self, *args, **options) -> None:
        csv_path = Path(options["csv"])
        if not csv_path.exists():
            raise CommandError(f"CSV file not found: {csv_path}")

        geocode_lookup = self._load_geocode_lookup(Path(options["geocode_cache"]))
        grouped_rows: dict[int, list[dict]] = defaultdict(list)

        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                opis_id = int(row["OPIS Truckstop ID"].strip())
                grouped_rows[opis_id].append(
                    {
                        "name": normalize_text(row["Truckstop Name"]),
                        "address": normalize_text(row["Address"]),
                        "city": normalize_text(row["City"]),
                        "state": normalize_text(row["State"]).upper(),
                        "rack_id": int(row["Rack ID"].strip())
                        if row["Rack ID"].strip()
                        else None,
                        "retail_price": Decimal(row["Retail Price"].strip()),
                    }
                )

        stations_to_create: list[FuelStation] = []
        raw_quotes_by_opis: dict[int, list[dict]] = {}
        stats = {"exact_city": 0, "state_fallback": 0}

        for opis_id, rows in grouped_rows.items():
            best_row = min(rows, key=lambda r: r["retail_price"])
            prices = [r["retail_price"] for r in rows]
            min_price = min(prices)
            max_price = max(prices)
            avg_price = (sum(prices) / Decimal(len(prices))).quantize(Decimal("0.0001"))

            city = best_row["city"]
            state = best_row["state"]
            coords, source = self._resolve_city_coords(city, state, geocode_lookup)
            if source == "state_centroid":
                stats["state_fallback"] += 1
            else:
                stats["exact_city"] += 1

            stations_to_create.append(
                FuelStation(
                    opis_id=opis_id,
                    name=best_row["name"],
                    address=best_row["address"],
                    city=city,
                    state=state,
                    country=country_for_state(state),
                    rack_id=best_row["rack_id"],
                    retail_price=min_price,
                    avg_retail_price=avg_price,
                    max_retail_price=max_price,
                    quote_count=len(rows),
                    latitude=coords[0] if coords else None,
                    longitude=coords[1] if coords else None,
                    geocode_source=source,
                )
            )
            raw_quotes_by_opis[opis_id] = rows

        us_places = self._build_us_places(geocode_lookup)

        with transaction.atomic():
            FuelPriceQuote.objects.all().delete()
            FuelStation.objects.all().delete()
            USPlace.objects.all().delete()

            FuelStation.objects.bulk_create(stations_to_create, batch_size=1000)

            opis_to_pk = dict(
                FuelStation.objects.values_list("opis_id", "id")
            )
            quotes_to_create: list[FuelPriceQuote] = []
            for opis_id, rows in raw_quotes_by_opis.items():
                station_id = opis_to_pk[opis_id]
                for r in rows:
                    quotes_to_create.append(
                        FuelPriceQuote(
                            station_id=station_id,
                            raw_name=r["name"],
                            rack_id=r["rack_id"],
                            retail_price=r["retail_price"],
                        )
                    )
            FuelPriceQuote.objects.bulk_create(quotes_to_create, batch_size=2000)
            USPlace.objects.bulk_create(us_places, batch_size=1000)

        invalidate_station_cache()

        self.stdout.write(
            self.style.SUCCESS(
                f"Ingested {len(stations_to_create)} unique FuelStations "
                f"({len(quotes_to_create)} price quotes), "
                f"{stats['exact_city']} city-geocoded, "
                f"{stats['state_fallback']} state-centroid fallbacks, "
                f"and {len(us_places)} USPlace entries."
            )
        )

    def _load_geocode_lookup(self, cache_path: Path) -> dict[tuple[str, str], tuple[float, float, str]]:
        lookup: dict[tuple[str, str], tuple[float, float, str]] = {}

        # Base offline coverage from geonamescache
        gc = geonamescache.GeonamesCache()
        for c in gc.get_cities().values():
            if c["countrycode"] in ("US", "CA"):
                key = (normalize_city_key(c["name"]), c["admin1code"].strip().upper())
                lookup.setdefault(key, (float(c["latitude"]), float(c["longitude"]), "geonamescache"))

        # High-coverage precomputed city/state geocodes (overrides/augments geonamescache)
        if cache_path.exists():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            for key_str, entry in data.items():
                city_part, state_part = key_str.rsplit("|", 1)
                key = (normalize_city_key(city_part), state_part.strip().upper())
                lookup[key] = (
                    float(entry["lat"]),
                    float(entry["lng"]),
                    entry.get("source", "precomputed"),
                )
        return lookup

    def _resolve_city_coords(
        self,
        city: str,
        state: str,
        lookup: dict[tuple[str, str], tuple[float, float, str]],
    ) -> tuple[tuple[float, float] | None, str]:
        for variant in city_key_variants(city):
            hit = lookup.get((variant, state))
            if hit:
                return (hit[0], hit[1]), hit[2]
        centroid = STATE_CENTROIDS.get(state)
        if centroid:
            return centroid, "state_centroid"
        return None, "pending"

    def _build_us_places(
        self,
        lookup: dict[tuple[str, str], tuple[float, float, str]],
    ) -> list[USPlace]:
        places_map: dict[tuple[str, str], USPlace] = {}

        gc = geonamescache.GeonamesCache()
        for c in gc.get_cities().values():
            if c["countrycode"] != "US":
                continue
            state = c["admin1code"].strip().upper()
            norm = normalize_city_key(c["name"])
            pop = int(c.get("population") or 0)
            key = (norm, state)
            existing = places_map.get(key)
            if existing is None or pop > existing.population:
                places_map[key] = USPlace(
                    name=c["name"],
                    name_normalized=norm,
                    state=state,
                    latitude=float(c["latitude"]),
                    longitude=float(c["longitude"]),
                    population=pop,
                )

        # Also index all US cities from our precomputed station geocode lookup
        for (norm, state), (lat, lng, _) in lookup.items():
            if country_for_state(state) != "US":
                continue
            key = (norm, state)
            if key not in places_map:
                places_map[key] = USPlace(
                    name=norm.title(),
                    name_normalized=norm,
                    state=state,
                    latitude=lat,
                    longitude=lng,
                    population=0,
                )

        return list(places_map.values())
