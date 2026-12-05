"""Vectorized route geometry utilities: Haversine, mileposts, and corridor projection."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from apps.stations.services import StationArrays

EARTH_RADIUS_MILES = 3958.7613


@dataclass(frozen=True, slots=True)
class CorridorStation:
    """A fuel station projected onto a specific route."""

    opis_id: int
    name: str
    address: str
    city: str
    state: str
    country: str
    retail_price: float
    avg_retail_price: float
    quote_count: int
    latitude: float
    longitude: float
    geocode_source: str
    milepost_miles: float
    distance_from_route_miles: float


def haversine_miles(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two WGS84 points in statute miles."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


def compute_cumulative_miles(coords_lng_lat: list[tuple[float, float]]) -> np.ndarray:
    """Return cumulative distance in miles along a [lng, lat] polyline."""
    n = len(coords_lng_lat)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    if n == 1:
        return np.array([0.0], dtype=np.float64)

    pts = np.asarray(coords_lng_lat, dtype=np.float64)
    lngs = np.radians(pts[:, 0])
    lats = np.radians(pts[:, 1])

    d_lat = np.diff(lats)
    d_lng = np.diff(lngs)
    a = (
        np.sin(d_lat / 2.0) ** 2
        + np.cos(lats[:-1]) * np.cos(lats[1:]) * np.sin(d_lng / 2.0) ** 2
    )
    seg_miles = 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.minimum(1.0, np.sqrt(a)))

    cum = np.empty(n, dtype=np.float64)
    cum[0] = 0.0
    np.cumsum(seg_miles, out=cum[1:])
    return cum


def simplify_polyline(
    coords_lng_lat: list[tuple[float, float]],
    *,
    tolerance_deg: float = 0.0015,
    max_points: int = 600,
) -> list[tuple[float, float]]:
    """
    Iterative Ramer-Douglas-Peucker simplification for crisp, lightweight GeoJSON maps.
    Preserves exact start/finish endpoints and major highway curves without recursion limits.
    """
    n = len(coords_lng_lat)
    if n <= 2 or n <= max_points:
        return [(round(c[0], 5), round(c[1], 5)) for c in coords_lng_lat]

    pts = np.asarray(coords_lng_lat, dtype=np.float64)
    keep = np.zeros(n, dtype=bool)
    keep[0] = True
    keep[-1] = True

    def _run_rdp(tol: float) -> np.ndarray:
        mask = keep.copy()
        stack: list[tuple[int, int]] = [(0, n - 1)]
        tol_sq = tol * tol
        while stack:
            lo, hi = stack.pop()
            if hi - lo <= 1:
                continue
            start_pt = pts[lo]
            end_pt = pts[hi]
            seg = end_pt - start_pt
            seg_len_sq = float(seg[0] * seg[0] + seg[1] * seg[1])
            sub = pts[lo + 1 : hi] - start_pt
            if seg_len_sq <= 1e-18:
                dist_sq = sub[:, 0] ** 2 + sub[:, 1] ** 2
            else:
                cross = sub[:, 0] * seg[1] - sub[:, 1] * seg[0]
                dist_sq = (cross * cross) / seg_len_sq
            rel_idx = int(np.argmax(dist_sq))
            if float(dist_sq[rel_idx]) > tol_sq:
                mid = lo + 1 + rel_idx
                mask[mid] = True
                stack.append((lo, mid))
                stack.append((mid, hi))
        return mask

    tol = tolerance_deg
    mask = _run_rdp(tol)
    # If a very winding coast-to-coast route still exceeds max_points, gently widen tolerance
    while int(mask.sum()) > max_points and tol < 0.02:
        tol *= 1.6
        mask = _run_rdp(tol)

    simplified = pts[mask]
    return [(round(float(p[0]), 5), round(float(p[1]), 5)) for p in simplified]


def project_stations_onto_route(
    coords_lng_lat: list[tuple[float, float]],
    cum_miles: np.ndarray,
    stations: StationArrays,
    max_corridor_miles: float,
) -> list[CorridorStation]:
    """
    Filter stations within `max_corridor_miles` of the route polyline and project each
    onto its nearest route milepost.
    """
    if len(coords_lng_lat) < 2 or stations.ids.size == 0:
        return []

    pts = np.asarray(coords_lng_lat, dtype=np.float64)
    route_lngs = pts[:, 0]
    route_lats = pts[:, 1]

    # Stage 1: Bounding-box prefilter
    lat_pad = max_corridor_miles / 69.0 + 0.1
    min_lat = float(route_lats.min()) - lat_pad
    max_lat = float(route_lats.max()) + lat_pad
    mid_lat_rad = math.radians(max(min(float(route_lats.mean()), 70.0), -70.0))
    lng_pad = max_corridor_miles / max(69.0 * math.cos(mid_lat_rad), 20.0) + 0.1
    min_lng = float(route_lngs.min()) - lng_pad
    max_lng = float(route_lngs.max()) + lng_pad

    bbox_mask = (
        (stations.lats >= min_lat)
        & (stations.lats <= max_lat)
        & (stations.lngs >= min_lng)
        & (stations.lngs <= max_lng)
    )
    bbox_indices = np.flatnonzero(bbox_mask)
    if bbox_indices.size == 0:
        return []

    # Stage 2: Coarse route-vertex proximity filter (handles diagonal routes cleanly)
    step = max(1, len(pts) // 450)
    sample_indices = list(range(0, len(pts), step))
    if sample_indices[-1] != len(pts) - 1:
        sample_indices.append(len(pts) - 1)
    sample_pts = pts[sample_indices]

    cand_lats = stations.lats[bbox_indices]
    cand_lngs = stations.lngs[bbox_indices]
    cos_ref = np.cos(np.radians(cand_lats))[:, None]

    # Local equirectangular miles between each bbox station and ~450 sampled vertices
    dlat_mi = (cand_lats[:, None] - sample_pts[None, :, 1]) * 69.0
    dlng_mi = (cand_lngs[:, None] - sample_pts[None, :, 0]) * 69.0 * cos_ref
    vertex_dist = np.sqrt(dlat_mi * dlat_mi + dlng_mi * dlng_mi)
    min_vertex_dist = np.min(vertex_dist, axis=1)

    # Allow generous margin for segment spacing before exact projection
    max_sample_gap = float(np.max(np.diff(cum_miles[::step]))) if len(cum_miles) > step else 25.0
    coarse_threshold = max_corridor_miles + max_sample_gap * 0.6 + 5.0
    coarse_positions = np.flatnonzero(min_vertex_dist <= coarse_threshold)
    if coarse_positions.size == 0:
        return []

    # Stage 3: Exact segment projection restricted to local windows near matching coarse vertices
    ax = route_lngs[:-1]
    ay = route_lats[:-1]
    bx = route_lngs[1:]
    by = route_lats[1:]
    mid_lats_rad = np.radians(0.5 * (ay + by))
    scale_x = 69.0 * np.cos(mid_lats_rad)
    scale_y = 69.0

    ab_x = (bx - ax) * scale_x
    ab_y = (by - ay) * scale_y
    ab_len_sq = ab_x * ab_x + ab_y * ab_y
    seg_lengths = np.diff(cum_miles)
    num_segs = len(ax)
    window_half = step + 2

    corridor: list[CorridorStation] = []
    for pos in coarse_positions:
        idx = int(bbox_indices[pos])
        s_lat = float(stations.lats[idx])
        s_lng = float(stations.lngs[idx])

        # Check segments surrounding all coarse vertices within threshold (handles looping routes)
        near_sample_cols = np.flatnonzero(vertex_dist[pos] <= coarse_threshold)
        seg_mask = np.zeros(num_segs, dtype=bool)
        for col in near_sample_cols:
            v_idx = sample_indices[int(col)]
            lo = max(0, v_idx - window_half)
            hi = min(num_segs, v_idx + window_half)
            seg_mask[lo:hi] = True
        local_segs = np.flatnonzero(seg_mask)
        if local_segs.size == 0:
            continue

        ap_x = (s_lng - ax[local_segs]) * scale_x[local_segs]
        ap_y = (s_lat - ay[local_segs]) * scale_y
        loc_ab_x = ab_x[local_segs]
        loc_ab_y = ab_y[local_segs]
        loc_len_sq = ab_len_sq[local_segs]

        with np.errstate(divide="ignore", invalid="ignore"):
            t = np.where(loc_len_sq > 1e-12, (ap_x * loc_ab_x + ap_y * loc_ab_y) / loc_len_sq, 0.0)
        t = np.clip(t, 0.0, 1.0)

        dx = ap_x - t * loc_ab_x
        dy = ap_y - t * loc_ab_y
        dist_sq = dx * dx + dy * dy

        best_local = int(np.argmin(dist_sq))
        best_dist = math.sqrt(float(dist_sq[best_local]))
        if best_dist > max_corridor_miles:
            continue

        best_seg = int(local_segs[best_local])
        milepost = float(cum_miles[best_seg] + t[best_local] * seg_lengths[best_seg])
        meta = stations.metadata[idx]
        corridor.append(
            CorridorStation(
                opis_id=meta["opis_id"],
                name=meta["name"],
                address=meta["address"],
                city=meta["city"],
                state=meta["state"],
                country=meta["country"],
                retail_price=meta["retail_price"],
                avg_retail_price=meta["avg_retail_price"],
                quote_count=meta["quote_count"],
                latitude=s_lat,
                longitude=s_lng,
                geocode_source=meta["geocode_source"],
                milepost_miles=round(milepost, 3),
                distance_from_route_miles=round(best_dist, 2),
            )
        )

    corridor.sort(key=lambda s: (s.milepost_miles, s.retail_price))
    return corridor
