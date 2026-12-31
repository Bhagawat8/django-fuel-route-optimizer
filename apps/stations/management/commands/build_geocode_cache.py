"""Offline management command to build data/city_state_geocodes.json from GeoNames + Photon."""

from __future__ import annotations

import csv
import io
import json
import logging
import time
import zipfile
from pathlib import Path

import geonamescache
import requests
from django.conf import settings
from django.core.management.base import BaseCommand

from apps.stations.geocoding_utils import (
    US_STATE_NAMES,
    city_key_variants,
    country_for_state,
    normalize_city_key,
    normalize_text,
)

logger = logging.getLogger(__name__)

GEONAMES_ZIP_URLS = (
    ("US", "https://download.geonames.org/export/zip/US.zip"),
    ("CA", "https://download.geonames.org/export/zip/CA.zip"),
)
GEONAMES_CITIES500_URL = "https://download.geonames.org/export/dump/cities500.zip"


class Command(BaseCommand):
    help = "Build precomputed data/city_state_geocodes.json for all unique CSV (City, State) pairs."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--skip-photon",
            action="store_true",
            help="Skip Photon HTTP fallback for remaining unmatched towns.",
        )

    def handle(self, *args, **options) -> None:
        csv_path = Path(settings.FUEL_ROUTER["FUEL_CSV_PATH"])
        out_path = Path(settings.FUEL_ROUTER["GEOCODE_CACHE_PATH"])
        out_path.parent.mkdir(parents=True, exist_ok=True)

        existing: dict[str, dict] = {}
        if out_path.exists():
            existing = json.loads(out_path.read_text(encoding="utf-8"))

        pairs: set[tuple[str, str]] = set()
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                city = normalize_text(row["City"])
                state = normalize_text(row["State"]).upper()
                if city and state:
                    pairs.add((city, state))

        self.stdout.write(f"Unique (City, State) pairs in CSV: {len(pairs)}")

        # Build lookup from geonamescache + GeoNames US/CA postal & cities500 dumps
        gazetteer: dict[tuple[str, str], tuple[float, float, str]] = {}
        gc = geonamescache.GeonamesCache()
        for c in gc.get_cities().values():
            if c["countrycode"] in ("US", "CA"):
                key = (normalize_city_key(c["name"]), c["admin1code"].strip().upper())
                gazetteer.setdefault(
                    key, (float(c["latitude"]), float(c["longitude"]), "geonamescache")
                )

        self._load_geonames_postal_zips(gazetteer)
        self._load_geonames_cities500(gazetteer)

        result: dict[str, dict] = dict(existing)
        unmatched: list[tuple[str, str]] = []

        for city, state in sorted(pairs):
            cache_key = f"{city}|{state}"
            if cache_key in result:
                continue
            hit = None
            for variant in city_key_variants(city):
                hit = gazetteer.get((variant, state))
                if hit:
                    break
            if hit:
                result[cache_key] = {
                    "lat": round(hit[0], 6),
                    "lng": round(hit[1], 6),
                    "source": hit[2],
                }
            else:
                unmatched.append((city, state))

        self.stdout.write(
            f"Resolved via GeoNames offline dumps: {len(result)}/{len(pairs)} "
            f"(remaining: {len(unmatched)})"
        )

        if unmatched and not options["skip_photon"]:
            self._resolve_via_photon(unmatched, result, out_path)

        sorted_result = dict(sorted(result.items()))
        out_path.write_text(json.dumps(sorted_result, indent=2), encoding="utf-8")
        self.stdout.write(
            self.style.SUCCESS(
                f"Saved {len(sorted_result)}/{len(pairs)} city/state geocodes to {out_path}"
            )
        )

    def _load_geonames_postal_zips(
        self, gazetteer: dict[tuple[str, str], tuple[float, float, str]]
    ) -> None:
        for country_code, url in GEONAMES_ZIP_URLS:
            self.stdout.write(f"Downloading GeoNames postal index for {country_code}...")
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                txt_name = f"{country_code}.txt"
                with zf.open(txt_name) as f:
                    for raw_line in io.TextIOWrapper(f, encoding="utf-8", errors="replace"):
                        parts = raw_line.rstrip("\n").split("\t")
                        if len(parts) < 11:
                            continue
                        place_name = parts[2].strip()
                        state_code = parts[4].strip().upper()
                        try:
                            lat = float(parts[9])
                            lng = float(parts[10])
                        except ValueError:
                            continue
                        if place_name and state_code:
                            key = (normalize_city_key(place_name), state_code)
                            gazetteer.setdefault(key, (lat, lng, "geonames_postal"))

    def _load_geonames_cities500(
        self, gazetteer: dict[tuple[str, str], tuple[float, float, str]]
    ) -> None:
        self.stdout.write("Downloading GeoNames cities500 dump...")
        resp = requests.get(GEONAMES_CITIES500_URL, timeout=60)
        resp.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf, zf.open("cities500.txt") as f:
            for raw_line in io.TextIOWrapper(f, encoding="utf-8", errors="replace"):
                parts = raw_line.rstrip("\n").split("\t")
                if len(parts) < 11:
                    continue
                country = parts[8].strip().upper()
                if country not in ("US", "CA"):
                    continue
                name = parts[1].strip()
                ascii_name = parts[2].strip()
                state_code = parts[10].strip().upper()
                try:
                    lat = float(parts[4])
                    lng = float(parts[5])
                except ValueError:
                    continue
                for candidate in (name, ascii_name):
                    if candidate and state_code:
                        key = (normalize_city_key(candidate), state_code)
                        gazetteer.setdefault(key, (lat, lng, "geonames_cities500"))

    def _resolve_via_photon(
        self,
        unmatched: list[tuple[str, str]],
        result: dict[str, dict],
        out_path: Path,
    ) -> None:
        session = requests.Session()
        session.headers["User-Agent"] = settings.FUEL_ROUTER["GEOCODER_USER_AGENT"]
        photon_url = settings.FUEL_ROUTER["GEOCODER_BASE_URL"]

        for idx, (city, state) in enumerate(unmatched, start=1):
            country = country_for_state(state)
            state_full = US_STATE_NAMES.get(state, state)
            country_name = "Canada" if country == "CA" else "USA"
            query = f"{city}, {state_full}, {country_name}"
            try:
                resp = session.get(
                    photon_url,
                    params={"q": query, "limit": 3},
                    timeout=10,
                )
                if resp.status_code == 200:
                    features = resp.json().get("features", [])
                    picked = self._pick_matching_feature(features, state, country)
                    if picked is not None:
                        result[f"{city}|{state}"] = {
                            "lat": round(picked[0], 6),
                            "lng": round(picked[1], 6),
                            "source": "photon",
                        }
            except requests.RequestException as exc:
                logger.debug("Photon lookup failed for %r: %s", query, exc)

            if idx % 25 == 0:
                out_path.write_text(json.dumps(dict(sorted(result.items())), indent=2), encoding="utf-8")
                self.stdout.write(f"Photon progress: {idx}/{len(unmatched)}...")
            time.sleep(0.12)

    def _pick_matching_feature(
        self, features: list[dict], state: str, country: str
    ) -> tuple[float, float] | None:
        target_state_full = US_STATE_NAMES.get(state, "").upper()
        for feat in features:
            props = feat.get("properties", {})
            cc = str(props.get("countrycode", "")).upper()
            if cc and cc != country:
                continue
            feat_state = str(props.get("state", "")).upper()
            if target_state_full and feat_state and feat_state != target_state_full:
                continue
            coords = feat.get("geometry", {}).get("coordinates")
            if coords and len(coords) >= 2:
                return float(coords[1]), float(coords[0])
        return None
