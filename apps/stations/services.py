"""Fast in-memory spatial index over geocoded FuelStation records."""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np

from .models import FuelStation


@dataclass(frozen=True, slots=True)
class StationArrays:
    """Columnar NumPy snapshot of geocoded stations for sub-millisecond corridor filtering."""

    ids: np.ndarray
    opis_ids: np.ndarray
    prices: np.ndarray
    lats: np.ndarray
    lngs: np.ndarray
    metadata: tuple[dict, ...]


_LOCK = threading.Lock()
_CACHE: dict[str, StationArrays] = {}


def invalidate_station_cache() -> None:
    """Clear the in-memory station spatial cache (call after ingestion or in tests)."""
    with _LOCK:
        _CACHE.clear()


def get_station_arrays(include_canada: bool = False) -> StationArrays:
    """Return a cached columnar snapshot of all geocoded stations."""
    cache_key = "all" if include_canada else "us"
    with _LOCK:
        if cache_key in _CACHE:
            return _CACHE[cache_key]

        qs = FuelStation.objects.filter(
            latitude__isnull=False,
            longitude__isnull=False,
        )
        if not include_canada:
            qs = qs.filter(country="US")

        rows = list(
            qs.values(
                "id",
                "opis_id",
                "name",
                "address",
                "city",
                "state",
                "country",
                "retail_price",
                "avg_retail_price",
                "quote_count",
                "latitude",
                "longitude",
                "geocode_source",
            )
        )

        if not rows:
            snapshot = StationArrays(
                ids=np.empty(0, dtype=np.int64),
                opis_ids=np.empty(0, dtype=np.int64),
                prices=np.empty(0, dtype=np.float64),
                lats=np.empty(0, dtype=np.float64),
                lngs=np.empty(0, dtype=np.float64),
                metadata=(),
            )
        else:
            snapshot = StationArrays(
                ids=np.array([r["id"] for r in rows], dtype=np.int64),
                opis_ids=np.array([r["opis_id"] for r in rows], dtype=np.int64),
                prices=np.array([float(r["retail_price"]) for r in rows], dtype=np.float64),
                lats=np.array([float(r["latitude"]) for r in rows], dtype=np.float64),
                lngs=np.array([float(r["longitude"]) for r in rows], dtype=np.float64),
                metadata=tuple(
                    {
                        "id": r["id"],
                        "opis_id": r["opis_id"],
                        "name": r["name"],
                        "address": r["address"],
                        "city": r["city"],
                        "state": r["state"],
                        "country": r["country"],
                        "retail_price": float(r["retail_price"]),
                        "avg_retail_price": float(r["avg_retail_price"]),
                        "quote_count": r["quote_count"],
                        "latitude": float(r["latitude"]),
                        "longitude": float(r["longitude"]),
                        "geocode_source": r["geocode_source"],
                    }
                    for r in rows
                ),
            )

        _CACHE[cache_key] = snapshot
        return snapshot
