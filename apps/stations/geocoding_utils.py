"""City/state normalization and offline lookup helpers for fuel stations and US places."""

from __future__ import annotations

import re

CA_PROVINCES: frozenset[str] = frozenset(
    {"AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT"}
)

US_STATE_NAMES: dict[str, str] = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
}

US_STATE_NAME_TO_CODE: dict[str, str] = {
    name.upper(): code for code, name in US_STATE_NAMES.items()
}

# Geographic centers for fallback only if a town cannot be resolved otherwise
STATE_CENTROIDS: dict[str, tuple[float, float]] = {
    "AL": (32.806671, -86.791130),
    "AK": (61.370716, -152.404419),
    "AZ": (33.729759, -111.431221),
    "AR": (34.969704, -92.373123),
    "CA": (36.116203, -119.681564),
    "CO": (39.059811, -105.311104),
    "CT": (41.597782, -72.755371),
    "DE": (39.318523, -75.507141),
    "DC": (38.897438, -77.026817),
    "FL": (27.766279, -81.686783),
    "GA": (33.040619, -83.643074),
    "HI": (21.094318, -157.498337),
    "ID": (44.240459, -114.478828),
    "IL": (40.349457, -88.986137),
    "IN": (39.849426, -86.258278),
    "IA": (42.011539, -93.210526),
    "KS": (38.526600, -96.726486),
    "KY": (37.668140, -84.670067),
    "LA": (31.169546, -91.867805),
    "ME": (44.693947, -69.381927),
    "MD": (39.063946, -76.802101),
    "MA": (42.230171, -71.530106),
    "MI": (43.326618, -84.536095),
    "MN": (45.694454, -93.900192),
    "MS": (32.741646, -89.678696),
    "MO": (38.456085, -92.288368),
    "MT": (46.921925, -110.454353),
    "NE": (41.125370, -98.268082),
    "NV": (38.313515, -117.055374),
    "NH": (43.452492, -71.563896),
    "NJ": (40.298904, -74.521011),
    "NM": (34.840515, -106.248482),
    "NY": (42.165726, -74.948051),
    "NC": (35.630066, -79.806419),
    "ND": (47.528912, -99.784012),
    "OH": (40.388783, -82.764915),
    "OK": (35.565342, -96.928917),
    "OR": (44.572021, -122.070938),
    "PA": (40.590752, -77.209755),
    "RI": (41.680893, -71.511780),
    "SC": (33.856892, -80.945007),
    "SD": (44.299782, -99.438828),
    "TN": (35.747845, -86.692345),
    "TX": (31.054487, -97.563461),
    "UT": (40.150032, -111.862434),
    "VT": (44.045876, -72.710686),
    "VA": (37.769337, -78.169968),
    "WA": (47.400902, -121.490494),
    "WV": (38.491226, -80.954453),
    "WI": (44.268543, -89.616508),
    "WY": (42.755966, -107.302490),
    # Canadian provinces present in CSV
    "AB": (53.933271, -116.576504),
    "BC": (53.726669, -127.647621),
    "MB": (53.760861, -98.813876),
    "NB": (46.565316, -66.461916),
    "NS": (44.681987, -63.744311),
    "ON": (51.253775, -85.323214),
    "QC": (52.939916, -73.549136),
    "SK": (52.939916, -106.450864),
    "YT": (64.282327, -135.000000),
}

_SPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[.'\"]+")


def normalize_text(value: str) -> str:
    """Collapse repeated whitespace and strip ends."""
    return _SPACE_RE.sub(" ", value.strip())


def normalize_city_key(city: str) -> str:
    """Produce a canonical uppercase city key for resilient dictionary lookups."""
    cleaned = _PUNCT_RE.sub("", normalize_text(city)).upper()
    return cleaned


def city_key_variants(city: str) -> list[str]:
    """Generate common US abbreviation variants (St <-> Saint, Ft <-> Fort, Mt <-> Mount)."""
    base = normalize_city_key(city)
    variants = [base]
    replacements = [
        ("ST ", "SAINT "),
        ("SAINT ", "ST "),
        ("FT ", "FORT "),
        ("FORT ", "FT "),
        ("MT ", "MOUNT "),
        ("MOUNT ", "MT "),
        ("STE ", "SAINTE "),
        ("N ", "NORTH "),
        ("S ", "SOUTH "),
        ("E ", "EAST "),
        ("W ", "WEST "),
    ]
    for src, dst in replacements:
        if base.startswith(src):
            variants.append(dst + base[len(src) :])
    aliases = {
        "NEW YORK": "NEW YORK CITY",
        "NEW YORK CITY": "NEW YORK",
        "WASHINGTON DC": "WASHINGTON",
    }
    if base in aliases:
        variants.append(aliases[base])
    return variants


def country_for_state(state_code: str) -> str:
    """Return 'CA' for Canadian provinces and 'US' for US states."""
    return "CA" if state_code.strip().upper() in CA_PROVINCES else "US"
